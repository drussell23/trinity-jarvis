"""One step of the vision loop: look, admit, act, settle, judge.

Both of the lean loop's ways of choosing the next action -- the agentic
turns (the Mind's vision, then Claude) and Anthropic's native computer tool
-- carry it out here, so a task has ONE record of what it did
(``causal_ledger``), ONE judgement of whether it is getting anywhere
(``loop_state``), and one set of rules for acting:

- ACCESSIBILITY FIRST. A plain click on a control the model names, when the
  target window has exactly one enabled control of that name that can be
  pressed, is that control's own press (``cursor_free.press``): no pointer,
  no coordinates to misread, and a background app takes it. Anything
  ambiguous, unnamed or opaque to Accessibility is a click at the point the
  model read off the picture (``cursor_free.click``, through the loop).
- NOTHING SIDE-EFFECTING TWICE. Each step is admitted by the ledger first.
- SETTLED ON EVIDENCE. After an action nothing is looked at until the
  target window has settled, as the capture stream itself reports it
  (``window_settle``): woken by the stream's commits, counting only what
  changed inside that window and not its learned flicker, ended at once
  when the window is closed, minimised, hidden or leaves the Space -- then
  one look. With no stream to wait on, one look at once; never a sleep.
- JUDGED. Each turn starts with a look; a stall, a cycle or a step that
  changed nothing earns one pivot, then a halt (``loop_stagnated``). A page
  that says it is busy is waited on once before that judgement.
- RECORDED FOR FORENSICS. An effectful step that dies leaves the desktop's
  state before it in the black box (``backend.vision.black_box``), which
  the cockpit draws.

The loop object supplies capture (``_capture_cu_screenshot``, which also
takes the windows on the screen with the picture: ``_seen``), the
picture-to-screen scale (``_cu_scale``) and the actuators
(``_execute_cu_action``). Nothing here reaches a model.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Tuple

from backend.vision import loop_state, window_settle
from backend.vision.causal_ledger import NOT_DISPATCHED, READ_ONLY, CausalLedger, Step, effects_policy

logger = logging.getLogger(__name__)

#: A press of a control from a view that is no longer current: the click at
#: the model's point is made instead (this is not a step without effect).
_STALE_VIEW = ("out of date", "no element")
#: Actions whose target can be one control's press.
_PRESSABLE = ("left_click",)
_KEYBOARD = ("key", "type", "hold_key")


@dataclass
class Looked:
    """One look at the screen: the picture, the windows with it, the target
    window's controls, and their state together."""

    png: Optional[str]
    seen: Optional[List[Dict[str, Any]]]
    view: Optional[Dict[str, Any]]
    sig: loop_state.Signature
    at: float


@dataclass
class Acted:
    ok: bool
    said: str                                   # the actuator's word, or the ledger's refusal
    changed: Optional[bool] = None              # did the screen change (None: cannot be told)
    refused: bool = False                       # the ledger refused it: nothing was done
    step: Optional[Step] = None
    after: Optional[Looked] = None
    modality: str = ""
    settle: str = ""                            # how the window settled (window_settle outcome), or ""

    @property
    def verification(self) -> str:
        """The action log's word for its effect."""
        if self.refused:
            return "skipped"
        return {True: "success", False: "fail", None: "inconclusive"}[self.changed]


def _words(text: Any) -> List[str]:
    return "".join(c if c.isalnum() else " " for c in str(text or "").casefold()).split()


def control_named(view: Optional[Mapping[str, Any]], target: Any) -> Optional[Dict[str, Any]]:
    """The ONE enabled, pressable control of *view* that *target* names: its
    label exactly, or else the label covering the most of *target* of those
    every word of which is in it ("Send" for "the Send button", "Send later"
    over "Send" for "the Send later button"). None when there is none, or
    when two are equally good."""
    wanted = _words(target)
    if not wanted or not isinstance(view, Mapping):
        return None
    controls = [e for e in view.get("elements") or () if isinstance(e, Mapping) and "press" in (e.get("can") or ())
                and e.get("enabled") is not False and _words(e.get("label"))]
    exact = [e for e in controls if _words(e.get("label")) == wanted]
    if len(exact) == 1:
        return dict(exact[0])
    if exact:
        return None
    within = [e for e in controls if set(_words(e.get("label"))) <= set(wanted)]
    if not within:
        return None
    most = max(len(set(_words(e.get("label")))) for e in within)
    best = [e for e in within if len(set(_words(e.get("label")))) == most]
    return dict(best[0]) if len(best) == 1 else None


_SAID: set = set()


def hands_kinds() -> Dict[str, str]:
    """``vision_loop.hands_kinds``: a modality or an action of this loop ->
    the hands' operation it is kept as (``hands_ledger.actions()``). Entries
    naming no operation of the hands are left out; missing or malformed:
    empty (no step is kept), said once."""
    try:
        from backend.core import hands_ledger, policy_file
        found = (policy_file.section("vision_loop") or {}).get("hands_kinds")
        known = set(hands_ledger.actions())
        # Not a mapping (absent, a list): .items() raises, and nothing is kept.
        kinds = {str(k): v for k, v in found.items() if isinstance(v, str) and v in known}
        dropped = sorted(str(k) for k in found if str(k) not in kinds)
        if dropped and "dropped" not in _SAID:
            _SAID.add("dropped")
            logger.warning("[LoopStep] vision_loop.hands_kinds names no operation of the hands for %s: "
                           "those steps are not kept", ", ".join(dropped))
        return kinds
    except Exception as exc:  # noqa: BLE001
        if "kinds" not in _SAID:
            _SAID.add("kinds")
            logger.warning("[LoopStep] %s: no step of the vision loop is kept for the hands' sense", exc)
        return {}


def hands_kind(action: str, modality: str, kinds: Mapping[str, str]) -> Optional[str]:
    """The hands' operation a step made by *modality* doing *action* is kept
    as: the modality's first (a control's own press is a press whatever the
    action), else the action's; None for a step that is not an operation."""
    return kinds.get(modality) or kinds.get(action)


def _on_ghost(window: Optional[Mapping[str, Any]]) -> bool:
    """Is *window* on JARVIS's own display, as the desktop watch knows the
    displays? False when that cannot be told (the user's, as the ledger keeps
    an unknown scope)."""
    try:
        from backend.core.desktop_watch import get_desktop_watch
        state = get_desktop_watch().state
        # No state, or no frame, raises here; a frame that is not four numbers
        # is on no display (display_of): either way, not on JARVIS's.
        return state.is_jarviss(state.display_of(tuple(int(v) for v in (window or {}).get("frame"))))
    except Exception:  # noqa: BLE001
        return False


class StepRunner:
    """One task's steps through *loop* (a ``LeanVisionLoop``)."""

    def __init__(self, loop: Any, *, settings: Optional[Mapping[str, Any]] = None,
                 effects: Optional[Mapping[str, Any]] = None, settle: Optional[Mapping[str, Any]] = None) -> None:
        self.loop = loop
        self.settings = dict(settings or loop_state.policy())
        self._settle_settings = dict(settle) if settle else None    # vision_loop.settle (window_settle.policy)
        self.progress = loop_state.Progress(self.settings)
        self.book = CausalLedger(float(self.settings["same_frame_max_fraction"]), effects or effects_policy())
        self.now: Optional[Looked] = None
        self._fresh = False                     # self.now was taken after the last step settled

    # ------------------------------------------------------------------ looking
    def _same(self, a: Optional[loop_state.Signature], b: Optional[loop_state.Signature]) -> Optional[bool]:
        return loop_state.same(a, b, float(self.settings["same_frame_max_fraction"]))

    async def look(self) -> Optional[Looked]:
        """A picture of the screen, the windows with it, and the target
        window's controls. None when the screen could not be captured."""
        from backend.core import cursor_free

        png = await self.loop._capture_cu_screenshot()
        if png is None:
            return None
        seen = getattr(self.loop, "_seen", None)
        window = loop_state.target_window(seen)
        pid = window.get("pid") if window else None
        view = await cursor_free.view(pid=int(pid)) if isinstance(pid, int) and pid > 0 else None
        size = (int(getattr(self.loop, "cu_display", (0, 0))[0]), int(getattr(self.loop, "cu_display", (0, 0))[1]))
        sig = await loop_state.signature(png, seen=seen, scale=getattr(self.loop, "_cu_scale", None), size=size,
                                         view=view, settings=self.settings)
        self.now = Looked(png, seen, view, sig, time.monotonic())
        return self.now

    async def begin_turn(self) -> Tuple[Optional[Looked], loop_state.Verdict]:
        """The screen at the start of a turn, and what to do about progress:
        GO, PIVOT (with what to tell the model) or HALT."""
        looked = self.now if self._fresh and self.now is not None else await self.look()
        self._fresh = False
        if looked is None:
            return None, loop_state.Verdict(loop_state.GO)
        self.progress.observe(looked.sig)
        if looked.sig.busy and self.progress.judging():
            waited_from = looked.sig
            latest: Dict[str, Looked] = {"looked": looked}

            async def read() -> loop_state.Signature:
                again = await self.look()
                if again is not None:
                    latest["looked"] = again
                return again.sig if again is not None else looked.sig
            await loop_state.settle_while_busy(read, looked.sig, self.settings)
            looked = latest["looked"]
            self.progress.states[-1] = looked.sig
            logger.info("[LoopStep] a busy window was waited on once (now %s)",
                        "still busy" if looked.sig.busy else "done")
            last = self.book.steps[-1] if self.book.steps else None
            if self._same(looked.sig, waited_from) is False and last is not None and last.outcome == "done" \
                    and last.changed(float(self.settings["same_frame_max_fraction"])) is False:
                # The page the last step started loading has finished: that
                # step took effect after all -- for the ledger (a Send that
                # landed late is not sent again) and for progress.
                last.post = looked.sig
                self.progress.unblock_last()
        verdict = self.progress.verdict()
        if verdict.kind != loop_state.GO:
            logger.info("[LoopStep] %s", verdict.why)         # NOT PROGRESSING ... / loop_stagnated: ...
        return looked, verdict

    async def _target(self) -> Optional[window_settle.Target]:
        """The window the next action is made in (the front window of the
        last look), for its settle; None when there was no look of it."""
        window = loop_state.target_window(self.now.seen) if self.now is not None else None
        if window is None or not isinstance(window.get("pid"), int):
            return None
        pid = int(window["pid"])
        bundle = ""
        try:
            from backend.ghost_hands import running_apps
            bundle = await asyncio.to_thread(running_apps.bundle_of, pid)
        except Exception:  # noqa: BLE001 -- not asked: learned under the pid instead
            pass
        view = self.now.view if self.now is not None else None
        role = "dialog" if isinstance(view, Mapping) and view.get("dialog") else "window"
        window_id = window.get("window_id")
        return window_settle.Target(pid=pid, window_id=int(window_id) if isinstance(window_id, int) else None,
                                    frame=tuple(float(v) for v in window["frame"]),  # type: ignore[arg-type]
                                    role=role, bundle=bundle)

    def _source(self) -> Optional[window_settle.Source]:
        """Where the loop's windows are seen settling (its ``settle_source``), or None."""
        source = getattr(self.loop, "settle_source", None)
        made = source() if callable(source) else None
        return made if isinstance(made, window_settle.Source) else None

    async def _settled(self, settler: window_settle.Settler) -> Tuple[Optional[Looked], window_settle.Settled]:
        """Wait for the target window to settle (``window_settle``), then look once."""
        settled = await settler.settled(float(self.settings["settle_max_s"]))
        if settled.outcome == window_settle.UNWATCHABLE:
            logger.info("[LoopStep] the window's settle cannot be watched (%s): one look now", settled.why)
        return await self.look(), settled

    # ------------------------------------------------------------------ acting
    def modality(self, action: str, params: Mapping[str, Any], target: Any) -> Tuple[str, Optional[Dict[str, Any]]]:
        """How a step is made: by the keyboard, by a control's own press
        (Accessibility first), or at a point."""
        if action in _KEYBOARD:
            return loop_state.KEYBOARD, None
        if action in _PRESSABLE and not params.get("text") and self.now is not None:
            control = control_named(self.now.view, target)
            if control is not None and loop_state.AX_PRESS in self.progress.remaining(target):
                return loop_state.AX_PRESS, control
        return loop_state.POINTER, None

    async def act(self, *, turn: int, action: str, params: Dict[str, Any], target: Any = "",
                  times: Any = 1) -> Acted:
        """Admit, carry out, settle and judge one step. A refusal of the
        ledger does nothing and says why. *times*: how many times the user
        asked for this action (``CausalLedger.admit``)."""
        before = self.now.sig if self.now is not None else None
        modality, control = self.modality(action, params, target)
        refusal = self.book.admit(action, params, target, modality=modality, now=before, times=times)
        if refusal:
            logger.info("[LoopStep] turn %d: %s %r not dispatched: %s", turn, action, str(target)[:40], refusal)
            # In the task's record, so the next prompt says why (whichever model reads it).
            held = self.book.begin(turn=turn, action=action, params=params, target=target, modality=modality,
                                   pre=before)
            self.book.end(held, outcome=NOT_DISPATCHED, post=before, said=refusal)
            self._keep_for_hands(action, modality, "refused", control=None)
            return Acted(False, refusal, refused=True, step=held, after=self.now, modality=modality)
        view_id = f"{(self.now.view or {}).get('view')}:{control['id']}" if control and self.now else ""
        step = self.book.begin(turn=turn, action=action, params=params, target=target, modality=modality,
                               pre=before, target_ax_id=view_id)
        effectful = step.effect != READ_ONLY
        box_before = await self._black_box_before() if effectful else None
        source = self._source() if effectful else None
        async with window_settle.arming(source, await self._target() if source is not None else None,
                                        settings=self._settle_settings) as settler:
            return await self._dispatch(turn, action, params, target, step, control, modality, before,
                                        effectful, box_before, settler)

    async def _dispatch(self, turn: int, action: str, params: Dict[str, Any], target: Any, step: Step,
                        control: Optional[Dict[str, Any]], modality: str, before: Optional[loop_state.Signature],
                        effectful: bool, box_before: Any, settler: window_settle.Settler) -> Acted:
        """Carry out one admitted step (its settle armed before it), then
        settle, judge and record it."""
        from backend.core import cursor_free

        try:
            ok, said = False, ""
            if control is not None:
                done = await cursor_free.press(self.now.view or {}, str(control["id"]))
                ok, said = cursor_free.outcome(done)
                if not ok and any(word in (said or "") for word in _STALE_VIEW):
                    control, modality = None, loop_state.POINTER
                    step.modality, step.target_ax_id = modality, ""
                else:
                    said = said or ""
            if control is None:
                ok, err = await self.loop._execute_cu_action(action, params)
                said = err or ""
        except BaseException as exc:                     # includes cancellation: the box says what was there
            self._black_box_died(step, box_before, exc)
            self.book.end(step, outcome="failed", post=None, said=type(exc).__name__)
            if isinstance(exc, Exception):              # a cancellation is the task ending, not the hands failing
                self._keep_for_hands(action, modality, "failed", control=control)
            raise
        settled: Optional[window_settle.Settled] = None
        if effectful and ok:
            after, settled = await self._settled(settler)
        elif effectful or action in ("screenshot", "wait"):
            after = await self.look()                   # refused or failed: one look, nothing to wait for
        else:
            after = self.now
        self._fresh = after is not None
        changed = (self.progress.after_step(target=target, modality=modality, before=before,
                                            after=after.sig if after else None, said=said)
                   if effectful else None)
        self.book.end(step, outcome="done" if ok else "failed", post=after.sig if after else None, said=said)
        self._keep_for_hands(action, modality, step.outcome, control=control, verified=changed, settled=settled)
        effect = {True: "the screen changed", False: "nothing changed", None: "effect not judged"}[changed]
        logger.info("[LoopStep] turn %d %s: %s %r%s modality: %s effect_class: %s -> %s, %s%s%s", turn,
                    step.step_id, action, str(target)[:40], f" ({step.typed} characters)" if step.typed else "",
                    modality, step.effect, step.outcome, effect,
                    " -- DONE FOR GOOD" if step.effect == "side_effecting" and ok and changed is not False else "",
                    f" (the window {settled.outcome}{': ' + settled.why if settled.why else ''})" if settled else "")
        return Acted(ok, said, changed, False, step, after, modality, settled.outcome if settled else "")

    def _keep_for_hands(self, action: str, modality: str, outcome: str, *, control: Optional[Mapping[str, Any]],
                        verified: Optional[bool] = None, settled: Optional[window_settle.Settled] = None) -> None:
        """A step closes: kept in the hands' own sense ledger
        (``core.hands_ledger``), as app_hands keeps its operations -- its
        structure only: the operation it counts as (``hands_kinds``), its
        outcome, the pressed control's role, the window's app and display,
        how long the window took to settle, and the code that made it. Never
        a word typed, said or read. NEVER raises; nothing waits on it."""
        try:
            from backend.core import hands_ledger, turn_trace
            kind = hands_kind(action, modality, hands_kinds())
            if kind is None:
                return
            window = loop_state.target_window(self.now.seen) if self.now is not None else None
            waited = settled.waited_s * 1000.0 if settled is not None and settled.moved else None
            hands_ledger.keep_soon(
                action=kind, outcome=outcome, verified=verified, role=(control or {}).get("role"),
                pid=(window or {}).get("pid"), ghost=_on_ghost(window), settle_ms=waited,
                judged_in=turn_trace.opened_in(skip=2))
        except Exception:  # noqa: BLE001 -- the sense's ledger is never a reason a step fails
            logger.debug("[LoopStep] a step was not kept for the hands' sense", exc_info=True)

    # ------------------------------------------------------------------ the black box
    @staticmethod
    async def _black_box_before() -> Any:
        try:
            from backend.vision import black_box
            return await black_box.capture() if black_box.enabled() else None
        except Exception:  # noqa: BLE001 -- forensics never stop a step
            return None

    @staticmethod
    def _black_box_died(step: Step, before: Any, exc: BaseException) -> None:
        if before is None:
            return
        try:
            from backend.vision import black_box
            black_box.note_forensics(black_box.forensic_payload(
                step_index=int(step.step_id.lstrip("s") or 0), action=step.intent, target=step.target,
                value=f"{step.typed} characters" if step.typed else "", error=repr(exc), before=before,
                after=None))
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ for the prompt
    def history(self) -> str:
        """What the task has done, for the next prompt (whichever model)."""
        return self.book.summary()


__all__ = ["Acted", "Looked", "StepRunner", "control_named"]
