"""What one vision task has done to the world, step by step.

The loop used to carry its history as a list of "action -> result" lines it
re-rendered into each prompt. Nothing in it said which actions were
harmless to repeat and which were not, so a Return that sent a message, or a
click on "Send", could be sent again on a later turn -- by the same model
misreading the screen, or by a cheaper one after a soft-cap downgrade,
which never saw the turns before it.

Each dispatched step is a :class:`Step`: its intent (action and target),
the Accessibility id it was pressed by, its EFFECT CLASS (read_only,
reversible, side_effecting -- from the policy, ``vision_loop.effects``),
the screen's state before and after (``loop_state.Signature``) and what the
actuator said. :meth:`CausalLedger.admit` is asked before every step: a
side-effecting step that already took effect is not done again while the
screen still shows its before or after state, and one whose effect cannot be
told, or that changed nothing, is retried only another way -- never blind.
:meth:`CausalLedger.summary` is what every turn's prompt carries forward,
whichever model reads it. Typed words are never in it: only how many.
"""
from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from backend.vision.loop_state import Signature, same

logger = logging.getLogger(__name__)

READ_ONLY = "read_only"
REVERSIBLE = "reversible"
SIDE_EFFECTING = "side_effecting"
#: A step's outcome when the ledger refused it: nothing was done.
NOT_DISPATCHED = "not dispatched"
#: A step done, found wrong, and undone by the one that did it (a message
#: field emptied of what it should not hold): a failure, counted against the
#: ceiling, whose retry on the state it restored is the recovery, not blind.
UNDONE = "undone"


def effects_policy() -> Dict[str, Any]:
    """``vision_loop.effects`` from the policy. Raises when missing."""
    from backend.core import policy_file

    # The policy file parsed once per change (policy_file), never per call.
    section = policy_file.section("vision_loop")
    found = dict(section.get("effects") or {})
    for key in ("read_only_actions", "side_effect_keys", "side_effect_words"):
        if not isinstance(found.get(key), list):
            raise ValueError(f"vision_loop.effects.{key} is not in the policy")
    for key in ("max_failed_attempts", "max_failures"):
        if not isinstance(found.get(key), int) or found[key] < 1:
            raise ValueError(f"vision_loop.effects.{key} is not in the policy (a whole number, at least 1)")
    return found


def _combo(text: Any) -> str:
    """A key combination in one spelling: "Cmd+Return" -> "cmd+return"."""
    aliases = {"command": "cmd", "super": "cmd", "meta": "cmd", "control": "ctrl", "option": "alt",
               "enter": "enter", "kp_enter": "enter"}
    parts = [p.strip().lower() for p in str(text or "").replace(" ", "").split("+") if p.strip()]
    return "+".join(aliases.get(p, p) for p in parts)


def _words(text: Any) -> List[str]:
    return "".join(c if c.isalnum() else " " for c in str(text or "").casefold()).split()


def effect_class(action: str, params: Mapping[str, Any], target: Any, effects: Mapping[str, Any]) -> str:
    """What *action* does to the world, as the policy says."""
    if action in effects["read_only_actions"]:
        return READ_ONLY
    if action == "key":
        return SIDE_EFFECTING if _combo(params.get("text")) in {_combo(k) for k in effects["side_effect_keys"]} \
            else REVERSIBLE
    if action == "type":
        text = str(params.get("text") or "")
        return SIDE_EFFECTING if "\n" in text or "\r" in text else REVERSIBLE
    words = set(effects["side_effect_words"])
    if any(w in words for w in _words(target)):
        return SIDE_EFFECTING
    return REVERSIBLE


@dataclass
class Step:
    step_id: str
    turn: int
    intent: str                        # the action
    target: str                        # what it was aimed at, as the model named it
    effect: str                        # READ_ONLY, REVERSIBLE or SIDE_EFFECTING
    modality: str                      # loop_state.POINTER / AX_PRESS / KEYBOARD
    key: str                           # the intent, for telling a repeat
    target_ax_id: str = ""             # the control pressed, when by Accessibility ("view:id")
    pre: Optional[Signature] = None
    post: Optional[Signature] = None
    outcome: str = ""                  # "done", "refused", "failed", UNDONE, or "" while under way
    said: str = ""                     # the actuator's word on it (never typed text)
    typed: int = 0                     # characters typed, when it typed
    #: Whether its effect was seen, when the one doing it could tell (the
    #: hands' evidence for the operation); None: told by the screen alone.
    verified: Optional[bool] = None

    def changed(self, max_fraction: float) -> Optional[bool]:
        verdict = same(self.pre, self.post, max_fraction)
        return None if verdict is None else not verdict


@dataclass
class Run:
    """One run of a way of working on the task's goal in an app -- the hands
    through its controls, or the agent by sight -- and how it ended."""

    way: str                           # "hands" or "sight"
    goal: str                          # the goal, as asked (its words folded)
    start: Optional[Signature]         # the app's state when it began
    failed: bool
    why: str                           # how it ended, in words


def _goal_key(goal: Any) -> str:
    return " ".join(str(goal or "").casefold().split())


def _intent_key(action: str, params: Mapping[str, Any], target: Any) -> str:
    """What makes two steps the same intent: the action, its target, the
    key combination, and -- for typing -- a digest of the text (kept in
    memory for this task only, never the text)."""
    text = params.get("text")
    digest = hashlib.sha256(str(text).encode("utf-8", "replace")).hexdigest()[:12] if action == "type" and text \
        else ""
    return "|".join([action, " ".join(str(target or "").casefold().split()),
                     _combo(text) if action == "key" else "", digest])


@dataclass
class CausalLedger:
    """One vision task's steps, in order."""

    max_fraction: float
    effects: Mapping[str, Any] = field(default_factory=effects_policy)
    steps: List[Step] = field(default_factory=list)
    #: How many times the user asked for each intent ("press Return twice"):
    #: fixed when the intent is first seen, so a later turn cannot raise it.
    allowance: Dict[str, int] = field(default_factory=dict)
    #: Each run of a way of working on a goal (:meth:`note_run`), in order.
    runs: List[Run] = field(default_factory=list)

    def failed(self, step: Step) -> bool:
        """Did *step* fail: the actuator said so, or it was done and its
        effect was not seen -- by the evidence for it when the one doing it
        could tell (``verified``), else by the screen not changing?"""
        if step.outcome in ("failed", UNDONE):
            return True
        if step.outcome != "done":
            return False
        if step.verified is not None:
            return not step.verified
        return step.changed(self.max_fraction) is False

    def _failure_refusal(self, key: str, modality: str, now: Optional[Signature]) -> Optional[str]:
        """Why a step of intent *key*, done by *modality*, is not tried again,
        from the task's failures: the same intent failed the same way on this
        same state (its reason said back); it failed that way as often as the
        policy allows (``max_failed_attempts``), whatever changed since; or
        the task has failed as many steps as the policy allows
        (``max_failures``). Another way (another modality) is another
        strategy, and is free -- under the task's own bound."""
        failures = [s for s in self.steps if self.failed(s)]
        if len(failures) >= int(self.effects["max_failures"]):
            return (f"not tried: this task has already failed {len(failures)} steps (the most allowed). "
                    "Say what could not be done, or ask the user.")
        mine = [s for s in failures if s.key == key and s.modality == modality]
        if not mine:
            return None
        last = mine[-1]
        why = f" ({last.said})" if last.said else ""
        if len(mine) >= int(self.effects["max_failed_attempts"]):
            return (f"not retried the same way: it failed {len(mine)} times by {modality} in this task "
                    f"(last {last.step_id}{why}). Reach it another way, or say it cannot be done.")
        if (last.outcome != UNDONE and now is not None and last.pre is not None
                and same(now, last.pre, self.max_fraction) is not False):
            return (f"not retried the same way: {last.step_id} failed on this same window{why}, and nothing has "
                    "changed since. Reach it another way, or say it cannot be done.")
        return None

    def note_run(self, way: str, goal: Any, start: Optional[Signature], *, failed: bool, why: str) -> None:
        """How a run of *way* on *goal* ended (:meth:`run_refusal` reads it)."""
        self.runs.append(Run(str(way), _goal_key(goal), start, bool(failed), str(why or "")[:240]))

    def run_refusal(self, way: str, goal: Any, now: Optional[Signature]) -> Optional[str]:
        """Why a run of *way* on *goal* is not started again: one already
        failed on this same state (its reason said back), or as often as the
        policy allows (``max_failed_attempts``). None: it may run. Read
        before the run asks any model anything."""
        key = _goal_key(goal)
        mine = [r for r in self.runs if r.way == way and r.goal == key and r.failed]
        if not mine:
            return None
        last = mine[-1]
        if len(mine) >= int(self.effects["max_failed_attempts"]):
            return (f"not tried again: that failed {len(mine)} times for this request ({last.why}). "
                    "Do it another way, or say it cannot be done.")
        if now is not None and last.start is not None and same(now, last.start, self.max_fraction) is not False:
            return (f"not tried again: that failed a moment ago on this same window ({last.why}), and nothing "
                    "has changed since. Do it another way, or say it cannot be done.")
        return None

    def classify(self, action: str, params: Mapping[str, Any], target: Any) -> str:
        return effect_class(action, params, target, self.effects)

    def _allowed(self, key: str, times: Any) -> int:
        """The repeats the user asked for, fixed at the first sight of *key*,
        within the policy's ``max_declared_repeats``."""
        if key not in self.allowance:
            try:
                asked = int(times)
            except (TypeError, ValueError):
                asked = 1
            cap = int(self.effects.get("max_declared_repeats", 1) or 1)
            self.allowance[key] = max(1, min(asked, cap))
        return self.allowance[key]

    def admit(self, action: str, params: Mapping[str, Any], target: Any, *, modality: str,
              now: Optional[Signature], times: Any = 1) -> Optional[str]:
        """None when the step may be dispatched; else why not, said so the
        model can act on it. Only a side-effecting step is ever refused.
        *times*: how many times the USER asked for this exact action ("press
        Return twice"): that many are done as asked, never one more -- a
        repeat the user did not ask for is still refused.

        Whatever its effect, a step that FAILED is not tried again while the
        screen is as it was when it failed, nor more often than the policy
        allows however the screen changed (:meth:`_failure_refusal`) -- and
        nothing is tried once the task has failed as many steps as allowed:
        a broken way is said back, never retried blind."""
        key = _intent_key(action, params, target)
        failing = self._failure_refusal(key, modality, now)
        if failing:
            return failing
        if self.classify(action, params, target) != SIDE_EFFECTING:
            return None
        allowed = self._allowed(key, times)
        earlier = [s for s in self.steps if s.key == key and s.outcome == "done"]
        if not earlier:
            return None
        landed = [s for s in earlier if s.changed(self.max_fraction) is True]
        if allowed > 1 and earlier[-1].changed(self.max_fraction) is True and len(landed) < allowed:
            return None                       # the user asked for it again, and the last one landed
        last = earlier[-1]
        if last.pre is None or now is None:
            return (f"not done again: {last.step_id} already did it and whether that took effect cannot be told. "
                    "Look at the screen and say whether it is done.")
        f = self.max_fraction
        later_changed = any(s.changed(f) is True for s in self.steps[self.steps.index(last) + 1:])
        if last.changed(f) is True:
            # It took effect. Again only once the screen shows something new
            # to do it to -- not its before or after state.
            if same(now, last.post, f) is not False or same(now, last.pre, f) is True:
                return (f"not done twice: {last.step_id} did it and the screen changed. If the task needs it "
                        "again, the screen must first show something new to do it to.")
            return None
        if same(last.pre, now, f) is False and not later_changed:
            # It looked ignored, but nothing done since explains the screen
            # having moved on: it landed late.
            return (f"not done twice: {last.step_id} looked ignored, but the screen has changed since and nothing "
                    "else done explains it, so it took effect. Look before doing it again.")
        tried = {s.modality for s in earlier}
        if modality in tried and not later_changed:
            return (f"not retried the same way: {last.step_id} did it by {modality} and nothing changed. "
                    "Reach the control another way, or say it cannot be done.")
        return None

    def begin(self, *, turn: int, action: str, params: Mapping[str, Any], target: Any, modality: str,
              pre: Optional[Signature], target_ax_id: str = "") -> Step:
        typed = len(str(params.get("text") or "")) if action == "type" else 0
        step = Step(f"s{len(self.steps) + 1}", turn, action, str(target or ""),
                    self.classify(action, params, target), modality, _intent_key(action, params, target),
                    target_ax_id, pre, typed=typed)
        self.steps.append(step)
        return step

    @staticmethod
    def end(step: Step, *, outcome: str, post: Optional[Signature], said: str = "",
            verified: Optional[bool] = None) -> None:
        step.outcome, step.post, step.said, step.verified = outcome, post, (said or "")[:240], verified

    def summary(self, limit: int = 12) -> str:
        """The steps so far, for the next prompt: what was done, whether it
        changed the screen, and which steps are done for good."""
        if not self.steps:
            return "  (nothing done yet in this task)"
        lines = []
        for step in self.steps[-limit:]:
            what = step.intent
            if step.target:
                what += f" {step.target!r}"
            if step.typed:
                what += f" ({step.typed} characters)"
            if step.modality:
                what += f" by {step.modality}"
            changed = step.changed(self.max_fraction)
            effect = {True: "the screen changed", False: "nothing changed", None: "effect not seen"}[changed]
            if step.outcome == NOT_DISPATCHED:
                effect = "nothing was done"
            outcome = step.outcome or "under way"
            line = f"  {step.step_id} (turn {step.turn}) {what} -> {outcome}, {effect}"
            if step.said:
                line += f" [{step.said}]"
            if step.effect == SIDE_EFFECTING and step.outcome == "done" and changed is not False:
                line += " -- DONE FOR GOOD: never repeat it"
            lines.append(line)
        skipped = len(self.steps) - len(lines)
        return (f"  ({skipped} earlier step(s) not shown)\n" if skipped else "") + "\n".join(lines)

    def side_effects_done(self) -> List[Step]:
        return [s for s in self.steps if s.effect == SIDE_EFFECTING and s.outcome == "done"
                and s.changed(self.max_fraction) is not False]


__all__ = ["CausalLedger", "NOT_DISPATCHED", "READ_ONLY", "REVERSIBLE", "Run", "SIDE_EFFECTING", "Step",
           "UNDONE", "effect_class", "effects_policy"]
