"""ToolUseOrchestrator — 397B model decides what tools to call, loops until done.

The model receives a goal + available tools, calls tools one at a time,
gets results back, reasons about next steps, and loops until it signals
done or max iterations is reached.

Uses Doubleword 397B (primary), Claude API (fallback).
Every tool call passes through Iron Gate before execution.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

try:  # Python 3.8+
    from typing import Protocol
except ImportError:  # pragma: no cover
    from typing_extensions import Protocol  # type: ignore

from backend.hud.tool_definitions import (
    TOOL_SCHEMAS,
    derived_tool_schemas,
    open_sessions_note,
    ToolCall,
    ToolResult,
    execute_tool,
    validate_tool_call,
)
from backend.core.owner import owner_full_name  # who the owner is, resolved when asked

logger = logging.getLogger(__name__)

_DEFAULT_MAX_ITER = int(os.environ.get("JARVIS_TOOLUSE_MAX_ITERATIONS", "10"))
_DEFAULT_TIMEOUT = float(os.environ.get("JARVIS_TOOLUSE_TIMEOUT_S", "120"))


@dataclass
class CommandResult:
    success: bool
    category: str
    steps_completed: int
    steps_total: int
    response_text: Optional[str]
    error: Optional[str]
    #: The command was understood and correctly dispatched, and is now waiting
    #: on somebody — an operator at a Touch ID prompt. Distinct from BOTH
    #: success and failure, and it needs to be: a gated capability suspends by
    #: design, and reporting that as `failed` would teach an operator that the
    #: consent boundary is a malfunction. Nothing that reads `success` breaks
    #: by ignoring this; the surfaces that narrate to a human read it.
    pending: bool = False


@dataclass
class LoopTurn:
    """What the model decided on one round of the tool loop."""

    tool_calls: List[ToolCall] = field(default_factory=list)
    #: The model said it is finished (with *summary*, and *error* if it failed).
    done: bool = False
    summary: str = ""
    error: Optional[str] = None
    #: Text with no tool call and no done signal -- in a protocol where prose
    #: is not completion (the JSON text protocol), the loop asks once.
    prose: str = ""


class TurnSource(Protocol):
    """The model side of the loop: one implementation per wire protocol."""

    async def next_turn(self, iteration: int) -> Optional[LoopTurn]:
        """The model's next decision; None when it answered nothing usable
        this round (the loop goes round again). Raises on a model failure."""

    def note_blocked(self, call: ToolCall, reason: str) -> None:
        """Tell the model a call was refused before it ran."""

    def note_result(self, call: ToolCall, result: Any) -> None:
        """Give the model a call's result."""

    def nudge(self) -> None:
        """One corrective re-prompt after prose that carried out nothing."""


class Toolbox(Protocol):
    """The execution side of the loop."""

    async def admit(self, call: ToolCall) -> Tuple[bool, str]:
        """May *call* run? ``(False, reason)`` refuses it."""

    async def run(self, call: ToolCall) -> Any:
        """Carry it out: a result with ``success``, ``output``, ``error``
        (and ``pending`` when it now waits on somebody)."""

    async def after(self, call: ToolCall, result: Any) -> None:
        """Narrate / report what just happened (never fails the loop)."""


async def run_tool_loop(
    turns: TurnSource,
    toolbox: Toolbox,
    *,
    max_iterations: int,
    timeout_s: float,
    category: str = "composite",
) -> CommandResult:
    """THE tool loop: the model decides, a tool runs, its result goes back to
    the model, until the model is done, a bound is reached, or a call waits
    on somebody. One loop for every caller -- the HUD's text protocol
    (:class:`ToolUseOrchestrator`) and the voice deep brain's native tool
    calls (``backend.core.voice_deep_brain``) differ only in their
    :class:`TurnSource` and :class:`Toolbox`.

    A user who stopped the command (``backend.core.command_cancel``) stops
    the loop at its next safe point -- before the model's next round and
    before each call -- and ``CommandInterrupted`` propagates; a call
    already running finishes. Outside a command the safe points do nothing.
    """
    from backend.core.command_cancel import CommandInterrupted, checkpoint

    t0 = time.monotonic()
    steps_completed = 0
    # One corrective re-prompt per goal — see the prose branch.
    nudged = False

    for iteration in range(max_iterations):
        # Timeout check
        if (time.monotonic() - t0) > timeout_s:
            return CommandResult(
                success=False, category=category, steps_completed=steps_completed,
                steps_total=iteration, response_text="Task timed out.",
                error=f"Timeout after {timeout_s}s",
            )

        checkpoint()
        # Call model
        try:
            turn = await turns.next_turn(iteration)
        except CommandInterrupted:
            raise
        except Exception as exc:
            logger.warning("[ToolUse] Model call failed at iteration %d: %s", iteration, exc)
            return CommandResult(
                success=False, category=category, steps_completed=steps_completed,
                steps_total=iteration, response_text=f"Model error: {exc}",
                error=str(exc),
            )

        if turn is None:
            continue

        # Done signal
        if turn.done:
            return CommandResult(
                success=not turn.error, category=category,
                steps_completed=steps_completed, steps_total=steps_completed,
                response_text=turn.summary or "Task completed.", error=turn.error,
            )

        if not turn.tool_calls:
            # PROSE IS NOT COMPLETION.
            #
            # This branch used to `return success=True` with
            # steps_completed=0 — so a model that answered "Sure, I'll lock
            # your screen for you" ended the turn having done NOTHING, and
            # reported success while doing it. Every capability behind the
            # tool loop was reachable and none of them fired. That is the
            # worst available outcome: silent no-op dressed as a result.
            #
            # A goal may legitimately be conversational ("what's on my
            # screen?" answered from a screenshot the model already has),
            # so prose is not an error either. The distinction is not
            # knowable from the text — but it IS knowable from whether we
            # have already asked.
            #
            # So: nudge ONCE, naming the failure, then believe the second
            # answer. No tool name is hardcoded; the correction points at
            # the tool list already in the prompt, so a capability added
            # tomorrow is covered by the same sentence.
            if not nudged and steps_completed == 0:
                nudged = True
                logger.info(
                    "[ToolUse] Model answered in prose with no tool call — "
                    "re-prompting once before accepting it as an answer")
                turns.nudge()
                continue

            return CommandResult(
                success=True, category=category, steps_completed=steps_completed,
                steps_total=steps_completed, response_text=turn.prose[:500],
                error=None,
            )

        # Execute each tool call
        for call in turn.tool_calls:
            is_safe, reason = await toolbox.admit(call)
            if not is_safe:
                logger.warning("[ToolUse] Iron Gate blocked: %s — %s", call.name, reason)
                turns.note_blocked(call, reason)
                continue

            checkpoint()  # a safe point: nothing new starts once stopped
            result = await toolbox.run(call)
            steps_completed += 1
            turns.note_result(call, result)

            status = "SUCCESS" if result.success else "FAILED"
            logger.info("[ToolUse] Step %d: %s(%s) → %s",
                        steps_completed, call.name, json.dumps(call.args)[:80], status)

            # Narrate what just happened — the organism speaks its actions
            await toolbox.after(call, result)

            if getattr(result, "pending", False) is True:
                # Understood and dispatched, now waiting on somebody: the
                # loop ends here; its caller resumes it when they answer.
                return CommandResult(
                    success=False, category=category, steps_completed=steps_completed,
                    steps_total=steps_completed, response_text=result.output,
                    error=None, pending=True,
                )

    # Max iterations reached
    return CommandResult(
        success=steps_completed > 0, category=category,
        steps_completed=steps_completed, steps_total=max_iterations,
        response_text=f"Completed {steps_completed} steps (max iterations reached).",
        error=None if steps_completed > 0 else "Max iterations without completing goal",
    )


class _TextProtocolTurns:
    """The HUD's protocol: the whole conversation as one prompt through
    ``prompt_only``, the model answering in JSON text."""

    def __init__(self, orchestrator: "ToolUseOrchestrator", prompt: str) -> None:
        self._o = orchestrator
        self._conversation = prompt

    async def next_turn(self, iteration: int) -> Optional[LoopTurn]:
        from backend.core.voice_brain_lane import DEEP
        raw = await self._o._dw.prompt_only(
            self._conversation,
            role=DEEP,
            caller_id=f"tooluse_iter{iteration}",
            max_tokens=2000,
        )
        if not raw or not raw.strip():
            return None
        parsed = self._o._parse_response(raw)
        if parsed.get("done"):
            return LoopTurn(done=True, summary=parsed.get("summary", "Task completed."),
                            error=parsed.get("error"))
        calls = [ToolCall.from_dict(tc) for tc in parsed.get("tool_calls", []) or []]
        if calls:
            return LoopTurn(tool_calls=calls)
        return LoopTurn(prose=raw.strip())

    def note_blocked(self, call: ToolCall, reason: str) -> None:
        self._conversation += (f"\n\nTool '{call.name}' was BLOCKED by safety gate: {reason}. "
                               "Try a different approach.")

    def note_result(self, call: ToolCall, result: Any) -> None:
        status = "SUCCESS" if result.success else "FAILED"
        self._conversation += (
            f"\n\nYou called: {call.name}({json.dumps(call.args)})"
            f"\nResult ({status}): {result.output or result.error}"
        )

    def nudge(self) -> None:
        self._conversation += (
            "\n\nYou replied with text and called no tool, and the "
            "goal has not been carried out yet. If it needs an "
            "action on this Mac, respond ONLY with "
            "{\"tool_calls\": [{\"name\": \"...\", \"args\": {...}}]} "
            "using a tool from the list above — full name including "
            "any dot. If the goal genuinely needs no action, "
            "respond with {\"done\": true, \"summary\": \"...\"}."
        )


class _HudToolbox:
    """The HUD's tools: the derived macOS / federated vocabulary behind the
    Iron Gate."""

    def __init__(self, orchestrator: "ToolUseOrchestrator") -> None:
        self._o = orchestrator

    async def admit(self, call: ToolCall) -> Tuple[bool, str]:
        return validate_tool_call(call)

    async def run(self, call: ToolCall) -> Any:
        # Pass vision analyzer for take_screenshot tool
        return await execute_tool(call, vision_analyzer=self._o._vision_analyzer)

    async def after(self, call: ToolCall, result: Any) -> None:
        await self._o._narrate_action(call, result)


class ToolUseOrchestrator:
    """Orchestrates the 397B tool-use loop."""

    def __init__(
        self,
        doubleword: Any,
        max_iterations: int = _DEFAULT_MAX_ITER,
        timeout_s: float = _DEFAULT_TIMEOUT,
        narrate_fn: Optional[Any] = None,
    ) -> None:
        self._dw = doubleword
        self._max_iter = max_iterations
        self._timeout = timeout_s
        # Narration callback: async fn(text) → speaks what JARVIS is doing
        # This is how the organism communicates its actions to the user in real-time.
        self._narrate_fn = narrate_fn
        # Vision analyzer: what is on screen, from the ONE vision client
        # (backend.vision.local_vision_client): the Mind picks the model and
        # applies the spending switch.
        self._vision_analyzer = self._make_vision_analyzer()

    def _make_vision_analyzer(self):
        """``async (prompt, image_b64) -> str``: the screenshot itself is sent
        to the vision model. (It used to be a text prompt that SAID a
        screenshot was attached, sent to a text model with no image -- a
        description of a screen nobody saw.) Raises when the screen could not
        be read, so the caller reports a capture without an analysis instead
        of an error text dressed as one."""
        import base64

        from backend.vision.local_vision_client import get_local_vision_client

        async def analyze(prompt: str, image_b64: str) -> str:
            image = base64.b64decode(image_b64.split(",", 1)[-1])
            answer = await get_local_vision_client().describe(
                image, prompt, priority="foreground",
                max_tokens=int(os.environ.get("JARVIS_VISION_ANALYSIS_MAX_TOKENS", "1000")))
            if not answer.ok:
                raise RuntimeError(f"the screen could not be read: {answer.error}")
            return answer.text

        return analyze

    async def execute(self, goal: str, screenshot_b64: Optional[str] = None) -> CommandResult:
        """Execute a goal using the 397B tool-use loop."""
        t0 = time.monotonic()
        # The DERIVED vocabulary, not the hand-written nine. This is the
        # line that lets the model say 'lock the screen' at all — the
        # capability existed in `macos_controller` the whole time and was
        # simply never named in the prompt.
        tool_list = json.dumps(list(derived_tool_schemas().values()), indent=2)

        # Namespaced tools reach whole subsystems — multi-space intelligence,
        # video streaming, ghost touch. The model needs to be told the dot is
        # part of the name, or it will helpfully "correct" `video.start_
        # streaming` to `start_streaming` and be blocked by the Iron Gate for a
        # tool that exists.
        namespace_note = (
            "\nSome tools are namespaced (e.g. 'space.analyze_desktop_spaces', "
            "'video.start_streaming', 'touch.watch_and_react'). Call them by "
            "their FULL name including the dot — 'space' reaches multi-space "
            "desktop intelligence, 'video' reaches continuous screen capture, "
            "'touch' reaches background UI automation.\n"
            "Tools that START a session keep running after they return. Only "
            "start one when the goal actually needs continuous observation, and "
            "stop it when you are done.\n"
        )


        system_prompt = (
            "You are JARVIS, an AI organism controlling a MacBook Pro. "
            "You have tools to interact with the Mac. Use them to accomplish the goal.\n\n"
            f"The user is {owner_full_name()}. When they say 'my profile' or 'my account', "
            "use their name to find the right page.\n\n"
            "Available tools:\n" + tool_list + "\n"
            + namespace_note + open_sessions_note() + "\n"
            "To call a tool, respond with JSON: {\"tool_calls\": [{\"name\": \"...\", \"args\": {...}}]}\n"
            "When the task is complete, respond with: {\"done\": true, \"summary\": \"what you did\"}\n"
            "If you cannot complete the task, respond with: {\"done\": true, \"summary\": \"why it failed\", \"error\": \"reason\"}\n\n"
            "Rules:\n"
            "- Call ONE tool at a time, wait for the result before deciding next action\n"
            "- After each action that changes the screen (open_url, vision_click, etc.), "
            "call take_screenshot to VERIFY the result — check if the page loaded correctly, "
            "if you see error messages like 'Page not found', or if you're on the right page\n"
            "- If you see an error (404, Page not found, wrong page), "
            "reason about what went wrong and try a different approach\n"
            "- Be efficient — don't call unnecessary tools\n"
            "- If a tool fails, adapt and try an alternative approach"
        )

        turns = _TextProtocolTurns(self, f"{system_prompt}\n\nGoal: {goal}")
        return await run_tool_loop(
            turns, _HudToolbox(self), max_iterations=self._max_iter, timeout_s=self._timeout,
        )

    async def _narrate_action(self, call: ToolCall, result: Any) -> None:
        """Narrate what JARVIS just did — the organism speaks truthfully.

        Only narrates meaningful actions (not wait, not take_screenshot).
        Uses natural language, not technical jargon.
        """
        if self._narrate_fn is None:
            return

        narration = None

        if call.name == "open_app":
            app = call.args.get("app_name", "the app")
            if result.success:
                narration = f"Opening {app}."
            else:
                narration = f"I couldn't find {app}."

        elif call.name == "open_url":
            url = call.args.get("url", "")
            # Extract domain for natural speech
            domain = url.replace("https://", "").replace("http://", "").split("/")[0]
            if result.success:
                narration = f"Navigating to {domain}."
            else:
                narration = f"Couldn't open {domain}."

        elif call.name == "take_screenshot":
            if result.success and "Page not found" in result.output:
                narration = "That page wasn't found. Let me try another approach."
            elif result.success and "error" in result.output.lower():
                narration = "I see an error on screen. Adjusting."

        elif call.name == "vision_click":
            target = call.args.get("target", "the element")
            if result.success:
                narration = f"Clicking {target}."

        elif call.name == "vision_type":
            if result.success:
                narration = "Typing."

        elif call.name == "press_key":
            pass  # Silent — key presses are boring to narrate

        elif call.name == "run_applescript":
            pass  # Silent — internal automation

        elif call.name == "bash":
            if result.success:
                narration = "Running a command."

        # Only speak if we have something meaningful to say
        if narration:
            try:
                await self._narrate_fn(narration)
            except Exception:
                pass  # TTS failure should never block execution

    def _parse_response(self, raw: str) -> dict:
        """Parse model response — try JSON, handle markdown fences, fallback."""
        text = raw.strip()
        # Strip markdown code fences
        if text.startswith("```"):
            lines = text.split("\n")
            text = "\n".join(lines[1:-1] if lines[-1].strip() == "```" else lines[1:])
            text = text.strip()

        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Try to find JSON object in the text
        json_match = re.search(r'\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}', text)
        if json_match:
            try:
                return json.loads(json_match.group())
            except json.JSONDecodeError:
                pass

        return {"done": True, "summary": text[:500]}
