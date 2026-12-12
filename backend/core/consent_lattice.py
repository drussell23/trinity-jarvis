"""
consent_lattice - several reasons to ask the user before a step, asked as ONE question, never weaker than any.

Two gates may each need the user's word before a step runs: the plan audit
(``agentic_safety_gate``: a step that reaches someone, deletes, spends or
changes security needs APPROVAL) and the hearing confirm-back
(``hearing_confirm``: a step planned from a doubtful hearing needs the user
to confirm what they SAID). Asked separately, the user is asked twice about
one step. Here each gate states what it needs as a typed
:class:`Requirement` -- what must be said (its disclosure), for how long an
answer holds, how sure JARVIS must be of the voice that answers, and what
form the answer takes -- and :func:`compose` makes them one:

* the disclosures are a UNION: the one question says everything each gate
  needs said;
* the constraints are an INTERSECTION, the strictest of each: the shortest
  lifetime, the highest voice assurance (``voice_gate.Assurance``), the
  strongest reply (a code said back is stronger than a yes).

A :class:`Receipt` is what one answer granted: per step (by the exact
content it will run with, ``hearing_confirm.digest``) the claims satisfied,
the voice that answered, until when. Each gate checks ITS OWN claim on it
before its step runs (:meth:`Receipt.satisfies`), and uses it once
(:meth:`Receipt.consume`): a receipt missing a claim, for other content,
another voice, or past its time grants that gate nothing. :meth:`revoke`
ends what is unused (a stopped task).

Pure data and rules: no store of its own (the answer is asked and judged
where it always was), and NEVER raises.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set, Tuple

RISK_APPROVAL = "risk_approval"
HEARING_DOUBT = "hearing_doubt"
CLAIMS = (RISK_APPROVAL, HEARING_DOUBT)

REPLY_YES = "yes"
REPLY_CODE = "code"
#: Weakest first: a code said back proves more than a yes.
REPLIES = (REPLY_YES, REPLY_CODE)


def _assurance_rank(level: str) -> int:
    """How sure of the voice *level* asks JARVIS to be (``voice_gate.Assurance.rank``);
    an unknown level is the strictest there is (it never weakens a composite)."""
    from backend.core.voice_gate import Assurance
    try:
        return Assurance(level).rank
    except ValueError:
        return max(a.rank for a in Assurance)


def _standing_rank(standing: str) -> int:
    """How sure of the owner a voice's standing is (``voice_gate.Standing``):
    verified > uncertain > not checked or rejected. An unknown standing is
    the least sure (it never satisfies anything it did not earn)."""
    from backend.core.voice_gate import Standing
    return {Standing.VERIFIED_OWNER.value: 2, Standing.UNCERTAIN_OR_MISSING.value: 1}.get(str(standing or ""), 0)


@dataclass(frozen=True)
class Requirement:
    """What one gate needs before step *step* (its index in the plan) runs."""

    claim: str
    step: int
    digest: str
    disclosure: str
    ttl_s: float
    assurance: str
    reply: str


@dataclass(frozen=True)
class Composite:
    """Several requirements as one question."""

    requirements: Tuple[Requirement, ...]

    @property
    def ttl_s(self) -> float:
        return min(r.ttl_s for r in self.requirements)

    @property
    def assurance(self) -> str:
        return max((r.assurance for r in self.requirements), key=_assurance_rank)

    @property
    def reply(self) -> str:
        return max((r.reply for r in self.requirements),
                   key=lambda r: REPLIES.index(r) if r in REPLIES else len(REPLIES))

    @property
    def disclosures(self) -> Tuple[str, ...]:
        """Every disclosure, once, in the order the requirements gave them."""
        return tuple(dict.fromkeys(r.disclosure for r in self.requirements if r.disclosure))

    def claims(self) -> Dict[str, Set[str]]:
        """Step digest -> the claims an answer to this question would satisfy."""
        out: Dict[str, Set[str]] = {}
        for r in self.requirements:
            out.setdefault(r.digest, set()).add(r.claim)
        return out

    def of(self, claim: str) -> Tuple[Requirement, ...]:
        return tuple(r for r in self.requirements if r.claim == claim)


def compose(requirements: Iterable[Requirement]) -> Optional[Composite]:
    """The requirements as one question, or None when there are none.
    Requirements of an unknown claim or reply are refused outright (a gate
    that cannot be named cannot be satisfied)."""
    held = tuple(requirements)
    if not held:
        return None
    for r in held:
        if r.claim not in CLAIMS or r.reply not in REPLIES or not r.digest or r.ttl_s <= 0:
            raise ValueError(f"not a consent requirement: {r}")
    return Composite(held)


@dataclass
class Receipt:
    """What one answer granted (see the module docstring)."""

    claims: Dict[str, Set[str]] = field(default_factory=dict)
    owner: str = ""
    until: float = 0.0

    @classmethod
    def granted(cls, composite: Composite, owner: str, *, now: Optional[float] = None) -> "Receipt":
        now = time.monotonic() if now is None else now
        return cls({d: set(c) for d, c in composite.claims().items()}, owner, now + composite.ttl_s)

    def satisfies(self, claim: str, digest: str, owner: str, *, now: Optional[float] = None) -> bool:
        """Does this receipt grant *claim* for a step of exactly *digest*,
        to a request whose speaker stood as *owner*, still in time? The voice
        that answered must be at least as sure of the owner as the request
        was (a verified answer grants an unchecked request; nothing less than
        verified grants a verified one); an answer nobody's voice gave grants
        nothing."""
        now = time.monotonic() if now is None else now
        return (claim in self.claims.get(digest, ())
                and _standing_rank(self.owner) >= max(1, _standing_rank(owner)) and now < self.until)

    def consume(self, claim: str, digest: str, owner: str, *, now: Optional[float] = None) -> bool:
        """:meth:`satisfies`, and used: True once, for one claim of one step."""
        if not self.satisfies(claim, digest, owner, now=now):
            return False
        self.claims[digest].discard(claim)
        return True

    def holds(self, claim: str) -> FrozenSet[str]:
        """The step digests *claim* is still granted for."""
        return frozenset(d for d, c in self.claims.items() if claim in c)

    def revoke(self) -> None:
        """Nothing it granted can be used any more."""
        self.claims.clear()
        self.until = 0.0


@dataclass
class PlanConsent:
    """One question for a plan whose request was doubtfully heard and whose
    steps need approval: the risk approvals and the hearing confirmations,
    as :func:`compose` makes them one. :meth:`evidence` is what the asking
    channel needs; :meth:`grant` gives each step its receipt once the answer
    is a yes from *owner*; :meth:`settled` tells the hearing ledger how it
    ended (``hearing_outcomes``)."""

    composite: Composite
    doubt: Any = None
    owner: str = ""
    receipt: Optional[Receipt] = None

    def hearing(self) -> Tuple[str, ...]:
        return tuple(dict.fromkeys(r.disclosure for r in self.composite.of(HEARING_DOUBT)))

    def evidence(self) -> Dict[str, Any]:
        """For the asking channel (``voice_approval``): what it must also say,
        and the strictest constraints it must hold the answer to."""
        return {"hearing": list(self.hearing()), "assurance": self.composite.assurance,
                "reply": self.composite.reply, "ttl_s": self.composite.ttl_s}

    def grant(self, steps: List[Dict[str, Any]], *, now: Optional[float] = None) -> Optional[Receipt]:
        """The yes's receipt, on every step of *steps* it covers (as
        ``consent_receipt``): each gate checks its own claim on it before its
        step runs. None when no voice answered (nothing to bind it to)."""
        if not self.owner:
            return None
        self.receipt = Receipt.granted(self.composite, self.owner, now=now)
        for index in {r.step for r in self.composite.requirements}:
            if 0 <= index < len(steps):
                steps[index]["consent_receipt"] = self.receipt
        return self.receipt

    async def settled(self, status: str, words: str = "") -> None:
        """How the one question ended, for the hearing ledger: a yes confirmed
        the reading; a no names what was meant (a correction) only when the
        user's words say so -- judged by the consent judge -- and is otherwise
        ambiguous between the risk and the hearing (never counted against
        the recogniser); no answer is unanswered. NEVER raises."""
        try:
            evidence = getattr(self.doubt, "evidence", None)
            if evidence is None:
                return
            from dataclasses import replace

            from backend.core import ghost_task, intent_audit
            from backend.voice import hearing_outcomes
            heard = replace(evidence, standing=self.owner or evidence.standing)
            if status == "approved":
                hearing_outcomes.confirm_settled(heard, ghost_task.GRANTED)
            elif status == "rejected":
                instead = ""
                if words:
                    # The judge names what was meant only with a no (``Reply.instead``).
                    instead = (await intent_audit.consent_reply("; ".join(self.hearing()), words)).instead
                hearing_outcomes.confirm_settled(heard, ghost_task.DENIED, instead, combined=not instead)
            else:
                hearing_outcomes.confirm_settled(heard, ghost_task.EXPIRED)
        except Exception:  # noqa: BLE001 -- what is learned never changes the answer
            import logging
            logging.getLogger(__name__).debug("[ConsentLattice] outcome not kept", exc_info=True)


def for_plan(steps: List[Dict[str, Any]], risky: Sequence[Tuple[int, Any]], *, declined: Set[int],
             gate: Any) -> Optional[PlanConsent]:
    """The plan's one question, when its request was doubtfully heard
    (``hearing_confirm.doubt_of`` the turn's utterance) and it has steps to
    approve: a RISK_APPROVAL for each of *risky* ((step index, the audit's
    assessment), held to the approving *gate*'s own lifetime), and a HEARING_DOUBT for each step that is irreversible and
    not declined -- as many as the hearing question's length bound lets the
    one question say whole; the rest are asked about where they run
    (``hearing_confirm.barrier``), step by step. None when the request was
    heard clearly, nothing is risky, or the hearing policy does not hold:
    the approval is asked alone, as before. NEVER raises."""
    try:
        if not risky:
            return None
        from backend.core.command_identity import command_utterance
        from backend.core.voice_approval import assurance as approval_assurance
        from backend.core.voice_gate import Assurance
        from backend.voice import hearing_confirm as hc

        doubt = hc.doubt_of(command_utterance.get())
        found = hc.policy()
        if doubt is None or found is None or not found["enabled"]:
            return None
        risk_ttl_s = float(gate.timeout_s())      # a gate that cannot say how long it waits: asked alone
        hearing: List[Requirement] = []
        said = 0
        for i, step in enumerate(steps):
            if i in declined:
                continue
            weighed = hc.Step.planned(str(i), step)
            if not hc.needs_confirm(weighed):
                continue
            disclosure = hc.sayable(weighed.goal, weighed.args)
            if not disclosure or said + len(disclosure) > found["max_question_chars"]:
                continue                                   # asked where it runs, on its own
            said += len(disclosure)
            hearing.append(Requirement(HEARING_DOUBT, i, weighed.digest, disclosure, found["lifetime_s"],
                                       Assurance.SPEAKER.value, REPLY_YES))
        if not hearing:
            return None
        risks = [Requirement(RISK_APPROVAL, i, hc.digest(str(steps[i].get("capability") or ""),
                                                          steps[i].get("args") if isinstance(steps[i].get("args"),
                                                                                             dict) else {},
                                                          str(steps[i].get("goal") or "")),
                             str(getattr(assessment, "text", "") or ""), risk_ttl_s, approval_assurance().value,
                             REPLY_CODE)
                 for i, assessment in risky]
        return PlanConsent(compose(risks + hearing), doubt)
    except Exception:  # noqa: BLE001 -- a fault asks the approval alone, as before (each gate still asks)
        import logging
        logging.getLogger(__name__).debug("[ConsentLattice] no combined question", exc_info=True)
        return None


__all__ = ["CLAIMS", "Composite", "HEARING_DOUBT", "REPLIES", "REPLY_CODE", "REPLY_YES", "RISK_APPROVAL",
           "PlanConsent", "Receipt", "Requirement", "compose", "for_plan"]
