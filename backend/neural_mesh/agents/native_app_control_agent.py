"""
JARVIS Neural Mesh — NativeAppControlAgent

Drives installed macOS applications using a vision-action loop:

  1. Verify app is installed via AppInventoryService (optional, graceful).
  2. Activate the target app via osascript.
  3. Capture a screenshot (screencapture -x -C).
  4. Send screenshot + goal to J-Prime vision server (free) for next-action
     inference; falls back to Claude API (paid) when J-Prime is unavailable.
  5. Execute the decided action (click / type / key / scroll). A click or a
     scroll is made without the user's cursor (backend.core.cursor_free):
     posted to the app's own window, never through the hardware pointer.
  6. Verify the action succeeded via a post-action screenshot + vision check.
  7. Repeat until the goal is achieved or max steps is reached.

Configuration (all via environment variables — no hardcoding):
  JARVIS_NATIVE_CONTROL_MAX_STEPS       — maximum loop iterations (default 10)
  JARVIS_NATIVE_CONTROL_STEP_DELAY      — seconds to wait between steps (default 1.0)
"""

from __future__ import annotations

from backend.core import capture_gate
import asyncio
import base64
import json
import logging
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

from backend.core.action_contract import agent_action, dispatch_action
from backend.core.sight_on_ghost import Acted
from ..base.base_neural_mesh_agent import BaseNeuralMeshAgent

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Env-var helpers
# ---------------------------------------------------------------------------

def _env_bool(key: str, default: bool) -> bool:
    val = os.getenv(key, "").lower()
    if val in ("true", "1", "yes"):
        return True
    if val in ("false", "0", "no"):
        return False
    return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except (ValueError, TypeError):
        return default


# ---------------------------------------------------------------------------
# Key code map for AppleScript key press — dynamically configurable via env
# ---------------------------------------------------------------------------

_DEFAULT_KEY_CODES: Dict[str, int] = {
    "enter": 36,
    "return": 36,
    "tab": 48,
    "escape": 53,
    "esc": 53,
    "space": 49,
    "delete": 51,
    "backspace": 51,
    "up": 126,
    "down": 125,
    "left": 123,
    "right": 124,
    "home": 115,
    "end": 119,
    "pageup": 116,
    "pagedown": 121,
}


def _load_key_codes() -> Dict[str, int]:
    """Return key-code map, allowing env override as JSON string."""
    raw = os.getenv("JARVIS_NATIVE_CONTROL_KEY_CODES", "").strip()
    if raw:
        try:
            overrides = json.loads(raw)
            merged = dict(_DEFAULT_KEY_CODES)
            merged.update({k.lower(): int(v) for k, v in overrides.items()})
            return merged
        except Exception as exc:
            logger.warning(
                "[NativeAppControlAgent] Failed to parse JARVIS_NATIVE_CONTROL_KEY_CODES: %s — "
                "using defaults.",
                exc,
            )
    return dict(_DEFAULT_KEY_CODES)


# ---------------------------------------------------------------------------
# Vision-action prompt template
# ---------------------------------------------------------------------------

_VISION_PROMPT_TEMPLATE = """You are JARVIS, an AI assistant physically controlling the macOS application: {app_name}.

You are executing step-by-step instructions like a human would.

CURRENT STEP: {current_step}
(This is step {step_number} of {total_steps} in the full plan)

FULL PLAN for context:
{plan_text}

Steps already completed:
{previous_actions_text}

The screenshot shows the screen as it is NOW -- AFTER the last action listed above. First judge
whether that action took effect, and report it as "last_action_worked" (true or false; null when
no action has been taken yet). If it did not, do not repeat it blindly: choose what the screen
calls for now.

Look at the screenshot carefully. Identify the UI element you need to interact with for the CURRENT STEP.

RULES:
- For "click" actions: describe the UI element by name, role, and nearby visible text. Do NOT guess pixel
  coordinates — the system will find the exact position automatically via the macOS Accessibility API.
- For "type" actions: provide the exact text to type.
- For "key" actions: provide the key name (e.g. "enter", "tab", "escape").
- Set "done": true ONLY when the CURRENT STEP is fully accomplished.
- Do NOT set "done": true just because you started the step — wait until you can see the result.
- If you need multiple actions for one step (e.g., click then type), do ONE action at a time.

Respond ONLY with valid JSON:
{{
  "last_action_worked": null,
  "done": false,
  "action_type": "click",
  "detail": {{"element": "search bar", "role": "text field", "near_text": "Chats"}},
  "message": "Clicking the search bar near the Chats heading"
}}

action_type must be one of: click, type, key, scroll
- click: detail must contain:
    "element"   (str) — short human-readable name of the element (e.g. "search bar", "Send button")
    "role"      (str, optional) — AX role hint: "button", "text field", "menu item", "checkbox", etc.
    "near_text" (str, optional) — visible label or text near the element to disambiguate
  Do NOT include pixel coordinates for click actions.
- type: detail.text (str) — text to type character by character
- key: detail.key (str) — "enter", "tab", "escape", "return"
- scroll: detail.direction ("up"/"down"), detail.amount (int pixels)

When the CURRENT STEP is complete (you can verify from the screenshot), respond:
{{
  "last_action_worked": true,
  "done": true,
  "action_type": "done",
  "detail": {{}},
  "message": "Step complete: [what was accomplished]"
}}"""


_STEP_PLANNER_PROMPT = """You are JARVIS, planning how to accomplish a task in the macOS application: {app_name}.

Task: {goal}

Break this into a numbered list of concrete, atomic steps that a screen automation tool can execute one at a time. Each step should be a single UI interaction (click something, type something, press a key).

Be very specific. For example, instead of "send a message", say:
1. Click on the message text input field at the bottom of the conversation
2. Type the message text: "Hello Zach"
3. Press Enter to send the message

Respond with ONLY a JSON array of step strings:
["Click on the search bar at the top", "Type 'Zach' in the search bar", "Click on Zach's conversation in the results list", ...]"""


class _UserScreen:
    """The user's screen: the app activated, ``screencapture`` of the main
    display, keys and typing through the agent's own executors, a pause
    between actions. Clicks and scrolls are made WITHOUT the user's cursor
    (``backend.core.cursor_free``): posted to the app's window, and refused
    -- with why -- when the window a position was read off has moved, left
    or been covered since the picture (the look taken with it)."""

    ghost = False

    def __init__(self, agent: "NativeAppControlAgent", app: str) -> None:
        self.agent, self.app = agent, app
        self._b64: Optional[str] = None
        self._seen: Optional[List[Dict[str, Any]]] = None      # the windows when the picture was taken

    async def prepare(self, step_delay: float) -> None:
        await self.agent._activate_app(self.app)
        await asyncio.sleep(step_delay)

    async def look(self, budget_s: float) -> Optional[str]:
        from backend.core import cursor_free

        self._b64 = await self.agent._take_screenshot()
        self._seen = await cursor_free.look() if self._b64 else None
        return self._b64

    def to_point(self, detail: Dict[str, Any], grid: Any) -> Dict[str, Any]:
        return self.agent._in_screen_points(detail, grid, self._b64 or "")

    async def click(self, detail: Dict[str, Any]) -> "Acted":
        return await self.agent._click_element(detail, self.app, seen=self._seen)

    async def type(self, text: str) -> "Acted":
        await self.agent._type_text(text)
        return Acted(True)

    async def key(self, combo: str) -> "Acted":
        await self.agent._press_key(combo)
        return Acted(True)

    async def scroll(self, direction: str, amount: int) -> "Acted":
        return await self.agent._scroll(direction, amount)

    async def settle(self, budget_s: float) -> None:
        await asyncio.sleep(budget_s)


class NativeAppControlAgent(BaseNeuralMeshAgent):
    """
    Neural Mesh agent that drives installed macOS apps via a vision-action loop.

    Uses J-Prime (GCP LLaVA vision server) as the free vision backbone and
    falls back to Claude API when J-Prime is unavailable.  All sub-process
    calls use asyncio.create_subprocess_exec to avoid blocking the event loop.
    """

    def __init__(self) -> None:
        super().__init__(
            agent_name="native_app_control_agent",
            agent_type="autonomy",
            capabilities={"native_app_control", "interact_with_app"},
            version="1.0.0",
            description=(
                "Vision-action loop agent that drives installed macOS applications "
                "using J-Prime vision; clicks and scrolls are posted to the app without the user's cursor."
            ),
        )
        self._app_inventory_service: Optional[Any] = None
        self._key_codes: Dict[str, int] = _load_key_codes()
        self._accessibility_resolver: Optional[Any] = None

    # ------------------------------------------------------------------
    # Lazy AccessibilityResolver accessor
    # ------------------------------------------------------------------

    def _get_resolver(self) -> Any:
        """Return a cached AccessibilityResolver instance (lazy init)."""
        if self._accessibility_resolver is None:
            from .accessibility_resolver import get_accessibility_resolver
            self._accessibility_resolver = get_accessibility_resolver()
        return self._accessibility_resolver

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def on_initialize(self, **kwargs) -> None:
        """Wire AppInventoryService — graceful if unavailable."""
        try:
            from backend.neural_mesh.agents.app_inventory_service import (
                AppInventoryService,
            )

            svc = AppInventoryService()
            await svc.initialize()
            self._app_inventory_service = svc
            logger.info(
                "[NativeAppControlAgent] AppInventoryService wired successfully."
            )
        except Exception as exc:
            logger.warning(
                "[NativeAppControlAgent] AppInventoryService unavailable (%s). "
                "App-installed checks will be skipped.",
                exc,
            )
            self._app_inventory_service = None

        # Discover installed/running apps for capability manifest.
        # AppInventoryService already enumerates apps; pull from it when
        # available, otherwise fall back to a lightweight inline query.
        self._discovered_apps: List[str] = []
        try:
            if self._app_inventory_service is not None:
                all_apps = await self._app_inventory_service.list_installed_apps()
                self._discovered_apps = [
                    a if isinstance(a, str) else a.get("name", str(a))
                    for a in (all_apps or [])
                ]
            if not self._discovered_apps:
                # Best-effort: read running processes from System Events
                proc = await asyncio.create_subprocess_exec(
                    "osascript", "-e",
                    "tell application \"System Events\" to get name of "
                    "every process whose background only is false",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
                if stdout:
                    self._discovered_apps = [
                        a.strip() for a in stdout.decode().split(",") if a.strip()
                    ]
        except Exception as _disc_err:
            logger.debug(
                "[NativeAppControlAgent] App discovery failed (non-fatal): %s",
                _disc_err,
            )

    # ------------------------------------------------------------------
    # Capability manifest — built from runtime-discovered app list
    # ------------------------------------------------------------------

    async def get_capability_manifest(self):  # type: ignore[override]
        """Return a CapabilityManifest populated from the discovered app list."""
        from ..data_models import CapabilityManifest

        return CapabilityManifest(
            agent_name=self.agent_name,
            agent_type=self.agent_type,
            capabilities=set(self.capabilities),
            supported_apps=list(getattr(self, "_discovered_apps", [])),
            supported_url_patterns=[],
            supported_task_types=[
                "system_command",
                "vision_action",
                "vision_verification",
                "native_app_control",
            ],
            metadata={
                "version": self.version,
                "backend": self.backend,
                "app_count": len(getattr(self, "_discovered_apps", [])),
            },
        )

    # ------------------------------------------------------------------
    # Task dispatch
    # ------------------------------------------------------------------

    async def execute_task(self, payload: Dict[str, Any]) -> Any:
        """Run the action *payload* names -- one this agent declares
        (``@agent_action`` below; ``action_contract.dispatch_action``). The
        declarations are the only list of what it does: the planner's
        catalogue and the dispatcher read the same ones."""
        return await dispatch_action(self, payload)

    # ------------------------------------------------------------------
    # Primary handler
    # ------------------------------------------------------------------

    @agent_action(
        "interact_with_app",
        summary=("Work INSIDE an installed macOS application BY SIGHT: it looks at the screen and "
                 "clicks, types and presses keys one step at a time until the goal is done -- tens "
                 "of seconds, and a vision-model call for every step. Work inside an app is "
                 "operate_app, through the app's own controls; this is for an app operate_app "
                 "found no readable controls in (ended=no_controls). Opening an application, a web "
                 "page or a web search (in a named browser too) is open_for_user, at once."),
        requires={"app_name": "the installed application to work in",
                  "goal": "what to do inside it, beyond opening it"},
        returns=("success, app (the application it worked in), steps_taken, "
                 "final_message; error when it could not"),
        confirms={"app_name": "app"},
        names={"app_name": "app"},
        # The instruction is the user's: a number in it is theirs, or asked about.
        quantities=("goal",),
    )
    async def _interact_with_app(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """The vision-action loop, alone on the screen (``core.screen_lease``:
        another actor -- the hands, or this agent for another request --
        waits its turn instead of typing into the same window)."""
        from backend.core.screen_lease import acting

        app_name = str(payload.get("app_name") or payload.get("app") or "").strip()
        async with acting(f"the vision agent in {app_name or 'an app'}"):
            return await self._interact_unleased(payload)

    async def _interact_unleased(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run the vision-action loop to achieve goal inside app_name.

        Args:
            payload: Must contain 'app_name' (str) and 'goal' (str).

        Returns:
            Dict with keys: success, goal, app, steps_taken, actions, final_message.
        """
        app_name: str = str(payload.get("app_name", "")).strip()
        goal: str = str(payload.get("goal", "")).strip()

        # --- Validation -------------------------------------------------------
        if not app_name:
            return {
                "success": False,
                "error": "app_name is required and must not be empty.",
                "goal": goal,
                "app": app_name,
                "steps_taken": 0,
                "actions": [],
                "final_message": "Validation failed: app_name is empty.",
            }

        if not goal:
            return {
                "success": False,
                "error": "goal is required and must not be empty.",
                "goal": goal,
                "app": app_name,
                "steps_taken": 0,
                "actions": [],
                "final_message": "Validation failed: goal is empty.",
            }

        # --- App installed check ----------------------------------------------
        if self._app_inventory_service is not None:
            try:
                check_result = await self._app_inventory_service.execute_task(
                    {"action": "check_app", "app_name": app_name}
                )
                if not check_result.get("found", False):
                    suggestion = (
                        f"'{app_name}' does not appear to be installed on this Mac. "
                        "Please install the application first or use the browser tier."
                    )
                    return {
                        "success": False,
                        "error": f"'{app_name}' is not installed.",
                        "suggestion": suggestion,
                        "goal": goal,
                        "app": app_name,
                        "steps_taken": 0,
                        "actions": [],
                        "final_message": suggestion,
                    }
            except Exception as exc:
                logger.warning(
                    "[NativeAppControlAgent] App check failed for '%s': %s -- proceeding anyway.",
                    app_name,
                    exc,
                )

        # --- Config -----------------------------------------------------------
        max_actions_per_step: int = int(os.getenv("JARVIS_NATIVE_CONTROL_MAX_ACTIONS_PER_STEP", "5"))
        step_delay: float = float(os.getenv("JARVIS_NATIVE_CONTROL_STEP_DELAY", "1.0"))

        # --- Where it works: the user's screen, or JARVIS's own display --------
        # (backend.core.ghost_mode: measured for each goal; on JARVIS's display
        # nothing is activated and the user's screen is never looked at).
        # --- Not again blind ----------------------------------------------------
        # (backend.vision.causal_ledger, the command's ledger for the app --
        # the hands' too): this goal already failed here by sight on the same
        # window, or as often as allowed: said back before any model is asked.
        from backend.core import app_hands
        start = await app_hands.app_state(app_name)
        refused = app_hands.run_refusal(app_hands.SIGHT, app_name, goal, start)
        if refused:
            return {"success": False, "error": refused, "goal": goal, "app": app_name, "steps_taken": 0,
                    "actions": [], "final_message": refused}

        from backend.core.command_cancel import checkpoint, race
        from backend.core.ghost_sight import SightUnavailable
        try:
            async with self._screen_for(app_name) as screen:
                # The user's stop (backend.core.command_cancel) is honoured at
                # every step below: waits are raced (cut off where they wait),
                # and no action starts after it.
                checkpoint()
                await race(screen.prepare(step_delay))
                result = await self._run_steps(screen, app_name, goal, max_actions_per_step, step_delay)
        except SightUnavailable as exc:
            return {"success": False, "error": str(exc), "goal": goal, "app": app_name, "steps_taken": 0,
                    "actions": [], "final_message": f"I couldn't see my own display to work in {app_name}: {exc}"}
        app_hands.note_run(app_hands.SIGHT, app_name, goal, start, failed=not result.get("success"),
                           why=str(result.get("final_message") or result.get("error") or ""))
        return result

    @asynccontextmanager
    async def _screen_for(self, app_name: str) -> AsyncIterator[Any]:
        """The screen this goal is worked on: :class:`_UserScreen`, or -- the
        app's window on JARVIS's display -- ``sight_on_ghost.GhostScreen``
        looking through the shared stream of that display."""
        from backend.core import ghost_mode, ghost_sight
        from backend.core.sight_on_ghost import GhostScreen
        from backend.ghost_hands.silent_actuator import SilentActuator

        actuator = SilentActuator.get_instance()
        workspace = await ghost_mode.workspace_for(actuator, app_name)
        if not workspace.ghost:
            yield _UserScreen(self, app_name)
            return
        logger.info("[NativeAppControlAgent] %s is on JARVIS's display: working by sight there", app_name)
        async with ghost_sight.watching(workspace.geometry) as eyes:
            yield GhostScreen(app_name, workspace, eyes, actuator)

    async def _run_steps(self, screen: Any, app_name: str, goal: str, max_actions_per_step: int,
                         step_delay: float) -> Dict[str, Any]:
        """The goal, step by step, on *screen*: look, ask the vision model,
        act, look again.

        Stopped by its user (``backend.core.command_cancel``): every wait with
        no effect on the world -- the plan, the picture, the vision model, the
        pause after an action -- is raced, so a stop cuts it off where it
        waits; every action is preceded by a safe point, so none starts after
        a stop and none is cut in half. The stop propagates as
        :class:`~backend.core.command_cancel.CommandInterrupted` (what was
        done is logged); a cancellation of the task itself propagates as it
        is."""
        from backend.core.command_cancel import CommandInterrupted, checkpoint, race

        actions_taken: List[Dict[str, Any]] = []
        try:
            return await self._steps(screen, app_name, goal, max_actions_per_step, step_delay, actions_taken,
                                     checkpoint, race)
        except CommandInterrupted as stop:
            logger.info("[NativeAppControlAgent] stopped by the user in %s after %d action(s): %s",
                        app_name, len(actions_taken), stop.reason)
            raise

    async def _steps(self, screen: Any, app_name: str, goal: str, max_actions_per_step: int, step_delay: float,
                     actions_taken: List[Dict[str, Any]], checkpoint: Any, race: Any) -> Dict[str, Any]:
        # --- Decompose goal into micro-steps ----------------------------------
        plan_steps, plan_was_cached = await race(self._decompose_goal(goal, app_name))
        logger.info(
            "[NativeAppControlAgent] Decomposed '%s' into %d steps: %s",
            goal, len(plan_steps), plan_steps,
        )

        # --- Step-by-step vision-action loop ----------------------------------
        final_message = f"Completed all {len(plan_steps)} steps."
        success = False
        plan_text = "\n".join(f"  {i+1}. {s}" for i, s in enumerate(plan_steps))

        for step_idx, current_step in enumerate(plan_steps):
            logger.info(
                "[NativeAppControlAgent] Step %d/%d: %s",
                step_idx + 1, len(plan_steps), current_step,
            )

            # Each step gets up to max_actions_per_step vision-action iterations
            step_done = False
            for action_num in range(max_actions_per_step):
                # Capture screenshot
                screenshot_b64 = await race(screen.look(step_delay))
                if screenshot_b64 is None:
                    logger.warning(
                        "[NativeAppControlAgent] Screenshot failed at step %d action %d.",
                        step_idx + 1, action_num + 1,
                    )
                    final_message = "Screenshot capture failed."
                    break

                # Ask vision model — now with current step context
                decision = await race(self._ask_jprime_for_action(
                    screenshot_b64, goal, app_name, actions_taken,
                    current_step=current_step,
                    step_number=step_idx + 1,
                    total_steps=len(plan_steps),
                    plan_text=plan_text,
                ))

                msg = decision.get("message", "")
                action_type = decision.get("action_type", "")
                detail = decision.get("detail", {})
                done = bool(decision.get("done", False))
                # Whether the LAST action took effect, judged in this same
                # look at the screen (it used to be 1-3 separate vision calls
                # after every action, whose answer was only logged).
                self._note_last_action(actions_taken, decision.get("last_action_worked"))
                if decision.get("failed"):
                    final_message = msg
                    logger.warning("[NativeAppControlAgent] %s", msg)
                    break
                from backend.vision.local_vision_client import position_of
                where = position_of(detail) if isinstance(detail, dict) else None
                if where is not None:
                    # Whatever shape the model gave it in ({x, y}, point_2d, a box).
                    detail = screen.to_point({**detail, "x": where[0], "y": where[1]}, decision.get("coordinate_grid"))

                actions_taken.append({
                    "plan_step": step_idx + 1,
                    "action_num": action_num + 1,
                    "step_description": current_step,
                    "action_type": action_type if not done else "done",
                    "detail": detail,
                    "message": msg,
                })

                if done:
                    step_done = True
                    logger.info(
                        "[NativeAppControlAgent] Step %d complete: %s",
                        step_idx + 1, msg,
                    )
                    break

                # Execute the action -- never started after a stop.
                checkpoint()
                try:
                    if action_type == "click":
                        acted = await screen.click(detail)
                    elif action_type == "type":
                        acted = await screen.type(str(detail.get("text", "")))
                    elif action_type == "key":
                        acted = await screen.key(str(detail.get("key", "")))
                    elif action_type == "scroll":
                        acted = await screen.scroll(str(detail.get("direction", "down")), int(detail.get("amount", 3)))
                    else:
                        acted = Acted(False, f"unknown action {action_type!r}")
                except Exception as exc:
                    logger.warning(
                        "[NativeAppControlAgent] Action error at step %d: %s",
                        step_idx + 1, exc,
                    )
                    acted = Acted(False, f"{type(exc).__name__}: {exc}")
                if not acted.ok:
                    # Said back to the model on its next look (the history
                    # marks it DID NOT TAKE EFFECT, with why).
                    actions_taken[-1]["worked"] = False
                    actions_taken[-1]["message"] = f"{msg} -- not done: {acted.why}"
                    logger.info("[NativeAppControlAgent] %s not done: %s", action_type, acted.why)

                await race(screen.settle(step_delay))

            if not step_done:
                if not final_message.startswith("I could not see"):
                    final_message = f"Step {step_idx + 1} did not complete: {current_step}"
                logger.warning("[NativeAppControlAgent] %s", final_message)
                break  # Stop plan execution if a step can't be completed

        else:
            # All steps completed successfully (for/else: no break)
            success = True
            final_message = f"All {len(plan_steps)} steps completed successfully."

        await self._remember_plan(goal, app_name, plan_steps, cached=plan_was_cached, worked=success)

        return {
            "success": success,
            "goal": goal,
            "app": app_name,
            "plan_steps": plan_steps,
            "steps_completed": step_idx + 1 if 'step_idx' in dir() else 0,
            "actions_taken": len(actions_taken),
            "actions": actions_taken,
            "final_message": final_message,
        }

    # ------------------------------------------------------------------
    # Goal Decomposition (Step Planner)
    # ------------------------------------------------------------------

    async def _decompose_goal(
        self, goal: str, app_name: str
    ) -> Tuple[List[str], bool]:
        """Break a high-level goal into atomic UI steps: ``(steps, cached)``.

        The StepPlanCache answers only for THIS request (its words, for this
        app); otherwise J-Prime or Claude plans. Nothing is stored here: a
        plan is kept only once its run has worked (``_remember_plan``).
        """
        # ------------------------------------------------------------------
        # 1. Cache lookup — fast, no LLM needed
        # ------------------------------------------------------------------
        try:
            from .step_plan_cache import get_step_plan_cache
            _cache = get_step_plan_cache()
            cached_steps = await _cache.get_cached_plan(goal, app_name)
            if cached_steps:
                logger.info(
                    "[NativeAppControlAgent] Plan cache HIT for '%s' (%d steps)",
                    goal[:60],
                    len(cached_steps),
                )
                return cached_steps, True
        except Exception as _exc:
            logger.debug(
                "[NativeAppControlAgent] Plan cache lookup failed: %s", _exc
            )

        # ------------------------------------------------------------------
        # 2. LLM decomposition — J-Prime then Claude
        # ------------------------------------------------------------------
        prompt = _STEP_PLANNER_PROMPT.format(app_name=app_name, goal=goal)
        steps: List[str] = []

        # Try J-Prime first (free)
        try:
            from backend.core.prime_client import get_prime_client
            client = await asyncio.wait_for(get_prime_client(), timeout=5.0)
            response = await asyncio.wait_for(
                client.send_vision_request(
                    image_base64="",  # No image needed for planning
                    prompt=prompt,
                    max_tokens=512,
                    temperature=0.2,
                ),
                timeout=30.0,
            )
            if response and response.content:
                steps = self._parse_plan_steps(response.content)
        except Exception as e:
            logger.debug("[NativeAppControlAgent] J-Prime planning failed: %s", e)

        # Try Claude (paid fallback)
        if not steps:
            try:
                # Through the one paid-call seam: the model the policy names for
                # "native_control_plan", the switches, the day's cap and the task's.
                from backend.core import voice_brain_lane
                text = await voice_brain_lane.claude_message(
                    "native_control_plan", [{"role": "user", "content": prompt}], max_tokens=512)
                if text:
                    steps = self._parse_plan_steps(text)
            except Exception as e:
                logger.debug("[NativeAppControlAgent] Claude planning failed: %s", e)

        # Heuristic fallback — generic steps based on goal keywords
        if not steps:
            steps = self._heuristic_decompose(goal, app_name)

        return steps, False

    async def _remember_plan(self, goal: str, app_name: str, steps: List[str], *,
                             cached: bool, worked: bool) -> None:
        """After a run: a plan that WORKED is kept for this request, a kept
        plan that worked again is counted, a kept plan that did not work is
        forgotten (``StepPlanCache.record_outcome``). A one-step plan is not
        worth keeping. 2026-11-14: a plan was stored when it was made, its run
        timed out, and it was replayed for another request."""
        try:
            from .step_plan_cache import get_step_plan_cache
            done = await get_step_plan_cache().record_outcome(
                goal, app_name, steps if len(steps) > 1 else [],
                replayed=cached, replayed_whole=cached, worked=worked)
            if done:
                logger.info("[NativeAppControlAgent] Plan for '%s' (%d steps): %s", goal[:60], len(steps), done)
        except Exception as exc:  # noqa: BLE001 -- the cache is an optimisation, never a reason to fail
            logger.debug("[NativeAppControlAgent] plan cache update failed: %s", exc)

    def _parse_plan_steps(self, raw_text: str) -> List[str]:
        """Parse JSON array of step strings from LLM response."""
        import json as _json
        import re
        cleaned = raw_text.strip()
        # Try direct JSON parse
        try:
            result = _json.loads(cleaned)
            if isinstance(result, list) and all(isinstance(s, str) for s in result):
                return result
        except _json.JSONDecodeError:
            pass
        # Try extracting JSON array from text
        match = re.search(r'\[[\s\S]*\]', cleaned)
        if match:
            try:
                result = _json.loads(match.group())
                if isinstance(result, list):
                    return [str(s) for s in result]
            except _json.JSONDecodeError:
                pass
        # Fall back to line-by-line numbered list
        lines = [
            re.sub(r'^\d+[\.\)]\s*', '', line.strip())
            for line in cleaned.split('\n')
            if line.strip() and re.match(r'^\d+[\.\)]', line.strip())
        ]
        return lines if lines else [cleaned]

    def _heuristic_decompose(self, goal: str, app_name: str) -> List[str]:
        """Simple keyword-based step decomposition when no LLM available."""
        goal_lower = goal.lower()
        steps = []

        if "message" in goal_lower or "send" in goal_lower:
            # Extract recipient name if present
            import re
            name_match = re.search(r'(?:to|message)\s+(\w+)', goal_lower)
            name = name_match.group(1).title() if name_match else "the contact"

            # Extract message content
            msg_match = re.search(r'(?:say|send|type|message)[:\s]+"?([^"]+)"?', goal_lower)
            message_text = msg_match.group(1) if msg_match else "Testing with JARVIS"

            steps = [
                f"Click on the search bar at the top of {app_name}",
                f"Type '{name}' in the search bar",
                f"Click on {name}'s conversation in the search results",
                f"Click on the message text input field at the bottom",
                f"Type the message: '{message_text}'",
                "Press Enter to send the message",
            ]
        elif "open" in goal_lower:
            steps = [f"The app {app_name} is already open and active"]
        else:
            steps = [goal]  # Single step — let vision figure it out

        return steps

    # ------------------------------------------------------------------
    # App activation
    # ------------------------------------------------------------------

    async def _activate_app(self, app_name: str) -> None:
        """Bring app_name to the foreground via osascript.

        Uses asyncio.create_subprocess_exec (not shell=True) to prevent
        command injection.  app_name is passed as a literal argument string.
        """
        script = f'tell application "{app_name}" to activate'
        try:
            proc = await asyncio.create_subprocess_exec(
                "osascript", "-e", script,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            if proc.returncode != 0:
                logger.warning(
                    "[NativeAppControlAgent] osascript activate returned %d: %s",
                    proc.returncode,
                    stderr.decode(errors="replace").strip(),
                )
        except asyncio.TimeoutError:
            logger.warning(
                "[NativeAppControlAgent] App activation timed out for '%s'.", app_name
            )
        except Exception as exc:
            logger.warning(
                "[NativeAppControlAgent] App activation error for '%s': %s", app_name, exc
            )

    # ------------------------------------------------------------------
    # Screenshot capture
    # ------------------------------------------------------------------

    async def _take_screenshot(self) -> Optional[str]:
        """Capture the current screen and return base64-encoded PNG.

        Uses screencapture -x -C (no sound, include cursor).

        Returns:
            Base64 PNG string, or None if capture fails.
        """
        tmp_path: Optional[str] = None
        try:
            with tempfile.NamedTemporaryFile(
                suffix=".png", delete=False, prefix="jarvis_nac_"
            ) as tmp:
                tmp_path = tmp.name

            proc = await asyncio.create_subprocess_exec(
                capture_gate.screencapture(), "-x", "-C", tmp_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=15.0)

            if proc.returncode != 0 or not Path(tmp_path).exists():
                logger.warning(
                    "[NativeAppControlAgent] screencapture failed (rc=%s).",
                    proc.returncode,
                )
                return None

            raw_bytes = Path(tmp_path).read_bytes()

            # Compress: resize to max 1536px wide + JPEG quality 80
            # Keeps images under 5MB for both J-Prime LLaVA and Claude fallback
            try:
                from PIL import Image
                import io
                img = Image.open(io.BytesIO(raw_bytes))
                max_dim = int(os.getenv("JARVIS_SCREENSHOT_MAX_DIM", "1536"))
                if max(img.size) > max_dim:
                    img.thumbnail((max_dim, max_dim), Image.LANCZOS)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=80)
                compressed = buf.getvalue()
                logger.debug(
                    "[NativeAppControlAgent] Screenshot compressed: %dKB → %dKB",
                    len(raw_bytes) // 1024,
                    len(compressed) // 1024,
                )
                return base64.b64encode(compressed).decode("ascii")
            except ImportError:
                # Pillow not available — send raw PNG
                return base64.b64encode(raw_bytes).decode("ascii")

        except asyncio.TimeoutError:
            logger.warning("[NativeAppControlAgent] Screenshot timed out.")
            return None
        except Exception as exc:
            logger.warning("[NativeAppControlAgent] Screenshot error: %s", exc)
            return None
        finally:
            if tmp_path:
                try:
                    Path(tmp_path).unlink(missing_ok=True)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Vision / LLM action inference
    # ------------------------------------------------------------------

    async def _ask_jprime_for_action(
        self,
        screenshot_b64: str,
        goal: str,
        app_name: str,
        previous_actions: List[Dict[str, Any]],
        current_step: str = "",
        step_number: int = 1,
        total_steps: int = 1,
        plan_text: str = "",
    ) -> Dict[str, Any]:
        """Determine the next UI action using J-Prime vision or Claude API.

        Decision hierarchy:
          1. J-Prime vision server (free, GCP LLaVA) -- tried first.
          2. Claude API vision (paid) -- fallback when J-Prime unavailable.
          3. No-op return -- when both are unavailable.

        Returns:
            Dict with keys: done, action_type, detail, message.
        """
        previous_actions_text = (
            "\n".join(
                f"  [{a.get('action_type', '?')}] {a.get('message', '?')}"
                + (" -- DID NOT TAKE EFFECT" if a.get("worked") is False else "")
                for a in previous_actions[-5:]  # Last 5 actions for context
            )
            if previous_actions
            else "  (none yet)"
        )

        prompt = _VISION_PROMPT_TEMPLATE.format(
            app_name=app_name,
            goal=goal,
            current_step=current_step or goal,
            step_number=step_number,
            total_steps=total_steps,
            plan_text=plan_text or goal,
            previous_actions_text=previous_actions_text,
        )

        # --- Attempt 1: the Mind (backend.core.prime_client -> the one vision
        # client). It picks the model that sees; nothing is started for it.
        unseen = ""
        try:
            from backend.core.prime_client import get_prime_client

            client = await asyncio.wait_for(get_prime_client(), timeout=5.0)
            from backend.vision.local_vision_client import LOCATE
            response = await asyncio.wait_for(
                client.send_vision_request(
                    image_base64=screenshot_b64,
                    prompt=prompt,
                    max_tokens=512,
                    temperature=0.1,
                    # Its answer is where to click -- the user's cursor, or the
                    # gated one on JARVIS's display: the most precise model.
                    role=LOCATE,
                ),
                timeout=60.0,
            )
            decision = self._parse_vision_response(response.content)
            decision["coordinate_grid"] = (response.metadata or {}).get("coordinate_grid")
            return decision
        except Exception as exc:
            unseen = str(exc) or type(exc).__name__
            logger.info(
                "[NativeAppControlAgent] the Mind could not look: %s -- trying Claude API.",
                unseen,
            )

        # --- Attempt 2: Claude API (paid fallback) ----------------------------
        try:
            # Through the one paid-call seam (the switches come first there):
            # the model the policy names for "native_control_act".
            from backend.core import voice_brain_lane
            raw_text = await asyncio.wait_for(
                voice_brain_lane.claude_message(
                    "native_control_act", max_tokens=512,
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "image/jpeg",
                                        "data": screenshot_b64,
                                    },
                                },
                                {"type": "text", "text": prompt},
                            ],
                        }
                    ]),
                timeout=60.0,
            )
            return self._parse_vision_response(raw_text)
        except Exception as exc:
            logger.warning(
                "[NativeAppControlAgent] Claude API vision fallback failed: %s", exc
            )

            unseen = f"{unseen}; Claude: {exc}"

        # --- Nothing could look: the step FAILED. Reported as "done", it was
        # counted as a completed step and the task as a success ("Terminal
        # has fetched your GPU details", 2026-11-11, with nothing fetched).
        return {
            "done": False,
            "failed": True,
            "action_type": None,
            "detail": {},
            "message": f"I could not see the screen, so I could not act: {unseen[:300]}",
        }

    def _in_screen_points(self, detail: Dict[str, Any], grid: Any, screenshot_b64: str) -> Dict[str, Any]:
        """A position the vision model gave, as a point of the main display.

        The model answers on its own grid (0-1000 for some models) or in
        pixels of the image it was sent -- a screenshot scaled down from a
        Retina capture -- and a click takes display points. Taken as points
        unchanged, the click landed somewhere else. Unconvertible: unchanged
        (the Accessibility lookup is tried first in any case)."""
        try:
            from backend.core.native_display import main_display_size
            from backend.vision.local_vision_client import to_pixels

            target = main_display_size()
            if target is None:
                return detail
            sent = target
            if not grid:
                import io
                from PIL import Image
                sent = Image.open(io.BytesIO(base64.b64decode(screenshot_b64))).size
            x, y = to_pixels(float(detail["x"]), float(detail["y"]),
                             grid=int(grid) if grid else None, sent=sent, target=target)
            return {**detail, "x": x, "y": y}
        except Exception as exc:  # noqa: BLE001
            logger.debug("[NativeAppControlAgent] position not converted: %s", exc)
            return detail

    def _parse_vision_response(self, raw_text: str) -> Dict[str, Any]:
        """Parse the vision model's JSON response into an action dict.

        Tolerates markdown code fences and partial JSON fragments.

        Args:
            raw_text: Raw LLM output text.

        Returns:
            Dict with keys: done, action_type, detail, message.
        """
        default: Dict[str, Any] = {
            "done": True,
            "action_type": None,
            "detail": {},
            "message": "Could not parse vision model response.",
        }

        if not raw_text:
            return default

        # Strip markdown code fences if present
        cleaned = raw_text.strip()
        if cleaned.startswith("```"):
            lines = cleaned.split("\n")
            inner = [
                l for i, l in enumerate(lines)
                if not (i == 0 or l.strip() == "```")
            ]
            cleaned = "\n".join(inner).strip()

        # Find the first JSON object in the text
        start = cleaned.find("{")
        end = cleaned.rfind("}") + 1
        if start == -1 or end <= start:
            logger.debug(
                "[NativeAppControlAgent] No JSON object found in: %.200s", raw_text
            )
            return default

        try:
            data = json.loads(cleaned[start:end])
        except json.JSONDecodeError as exc:
            logger.debug(
                "[NativeAppControlAgent] JSON parse error (%s) in: %.200s", exc, raw_text
            )
            return default

        return {
            "done": bool(data.get("done", False)),
            "action_type": data.get("action_type"),
            "detail": data.get("detail", {}),
            "message": str(data.get("message", "")),
        }

    # ------------------------------------------------------------------
    # Action executors
    # ------------------------------------------------------------------

    async def _click_element(self, detail: Dict[str, Any], app_name: str, *,
                             seen: Optional[List[Dict[str, Any]]] = None) -> Acted:
        """Click a UI element of *app_name*, without the user's cursor.

        The first way that finds it is the click, and what the click came to
        is the answer (``Acted``: done, or why not):

          1. AccessibilityResolver (AX tree) -- the element's exact position,
             read now.
          2. The position the vision model gave, read off the picture -- so
             with the look taken with that picture (*seen*): a window that
             moved, left or was covered since is refused, not clicked.
          3. System Events, by the element's description -- it presses the
             element itself; no position, no pointer.

        A position is clicked through ``backend.core.cursor_free``: posted to
        the app's own window (named by its pid, so a click meant for this app
        is never taken by another app's window in front of it). A refusal
        means nothing was done, so the next way is tried; the last refusal is
        what is said.

        Args:
            detail:   The detail dict from the vision model response.
                      Expected keys: element (str), role (str, opt), near_text (str, opt).
                      May also contain x/y (already display points).
            app_name: The macOS application the element is in.
        """
        element_desc = detail.get("element", "")
        role = detail.get("role")
        near_text = detail.get("near_text")
        why = "no way to click it was found"

        # 1. AccessibilityResolver (exact position via AX tree)
        try:
            resolver = self._get_resolver()
            coords = await resolver.resolve(
                description=element_desc,
                app_name=app_name,
                role=role,
                near_text=near_text,
            )
            if coords:
                logger.info(
                    "[NativeAppControlAgent] AX resolved '%s' → (%d, %d)",
                    element_desc, coords["x"], coords["y"],
                )
                done = await self._click_point(coords["x"], coords["y"], app_name)
                if done.ok:
                    return done
                why = done.why
        except Exception as exc:
            logger.debug("[NativeAppControlAgent] AX resolution failed: %s", exc)

        # 2. Fallback: the vision model's position, read off the picture
        if "x" in detail and "y" in detail:
            logger.info(
                "[NativeAppControlAgent] AX miss — using vision coordinates (%s, %s)",
                detail["x"], detail["y"],
            )
            done = await self._click_point(int(detail["x"]), int(detail["y"]), app_name, seen=seen)
            if done.ok:
                return done
            why = done.why

        # 3. Last resort: System Events presses the element by its description
        if element_desc:
            logger.info(
                "[NativeAppControlAgent] Trying AppleScript click for '%s'",
                element_desc,
            )
            try:
                safe_desc = element_desc.replace('"', '\\"')
                safe_app = app_name.replace('"', '\\"')
                script = (
                    f'tell application "System Events" to tell process "{safe_app}" '
                    f'to click (first UI element of window 1 whose description contains "{safe_desc}")'
                )
                proc = await asyncio.create_subprocess_exec(
                    "osascript", "-e", script,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                await asyncio.wait_for(proc.wait(), timeout=10.0)
                if proc.returncode == 0:
                    return Acted(True)
            except Exception as exc:
                logger.debug(
                    "[NativeAppControlAgent] AppleScript click failed: %s", exc
                )

        logger.warning(
            "[NativeAppControlAgent] Could not click element (%s): %s", why, detail,
        )
        return Acted(False, why)

    async def _click_point(self, x: int, y: int, app_name: str, *,
                           seen: Optional[List[Dict[str, Any]]] = None) -> Acted:
        """Click a point of the screen in *app_name*'s window, without the
        user's cursor: ``backend.core.cursor_free``, the one way any part of
        JARVIS clicks at a position. What the worker answered is what is
        said -- a click an app in the background may have ignored says so,
        and is not repeated blind. NEVER raises."""
        from backend.core import cursor_free
        from backend.ghost_hands import running_apps

        try:
            pid = await asyncio.to_thread(running_apps.pid_for, app_name)
        except Exception:  # noqa: BLE001 -- unnamed: the app whose window is at the point
            pid = None
        with_look: Dict[str, Any] = {"seen": seen} if seen is not None else {}
        try:
            done = await cursor_free.click((x, y), pid=pid, **with_look)
        except Exception as exc:  # noqa: BLE001
            return Acted(False, f"the click could not be asked for ({type(exc).__name__}: {exc})")
        ok, said = cursor_free.outcome(done)
        logger.debug("[NativeAppControlAgent] click(%d, %d) in %s: %s", x, y, app_name,
                     done.get("how") if ok else said)
        return Acted(ok, said or "")

    async def _type_text(self, text: str) -> None:
        """Type text using AppleScript keystroke.

        Escapes backslashes and double-quotes so the generated AppleScript
        string literal is always valid.
        """
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        script = f'tell application "System Events" to keystroke "{escaped}"'
        proc = await asyncio.create_subprocess_exec(
            "osascript", "-e", script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=15.0)
        logger.debug(
            "[NativeAppControlAgent] type_text length=%d via AppleScript", len(text)
        )

    async def _press_key(self, key: str) -> None:
        """Press a named key using AppleScript key code.

        Key names are resolved via the dynamic key-code map.  Unknown key
        names fall back to a direct keystroke call.
        """
        key_lower = key.strip().lower()
        key_code = self._key_codes.get(key_lower)

        if key_code is not None:
            script = f"tell application \"System Events\" to key code {key_code}"
        else:
            escaped = key_lower.replace("\\", "\\\\").replace('"', '\\"')
            script = f'tell application "System Events" to keystroke "{escaped}"'
            logger.debug(
                "[NativeAppControlAgent] Unknown key name '%s' -- using keystroke fallback.",
                key,
            )

        proc = await asyncio.create_subprocess_exec(
            "osascript", "-e", script,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), timeout=10.0)
        logger.debug("[NativeAppControlAgent] press_key('%s') via AppleScript", key)

    async def _scroll(self, direction: str, amount: int = 3) -> Acted:
        """Scroll the window in front *amount* lines *direction* ("up",
        "down"), without the user's cursor (``backend.core.cursor_free``).
        What the worker answered is what is said. (The AppleScript this
        replaces -- ``System Events ... scroll window by N`` -- is not a
        command System Events has: it failed every time and the step was
        reported as done.) NEVER raises."""
        from backend.core import cursor_free

        try:
            done = await cursor_free.scroll(None, direction=direction.strip().lower(), amount=abs(int(amount)))
        except Exception as exc:  # noqa: BLE001
            return Acted(False, f"the scroll could not be asked for ({type(exc).__name__}: {exc})")
        ok, said = cursor_free.outcome(done)
        logger.debug("[NativeAppControlAgent] scroll(direction=%s, amount=%d): %s", direction, amount,
                     done.get("how") if ok else said)
        return Acted(ok, said or "")

    # ------------------------------------------------------------------
    # The last action's effect -- judged with the next decision
    # ------------------------------------------------------------------

    @staticmethod
    def _note_last_action(actions_taken: List[Dict[str, Any]], worked: Any) -> None:
        """Record the model's verdict on the last action (from the decision
        that looked at the screen after it) on that action -- the next
        decision's history says it -- and say so when it did not take effect."""
        if not actions_taken or not isinstance(worked, bool):
            return
        last = actions_taken[-1]
        last["worked"] = worked
        if not worked:
            logger.warning("[NativeAppControlAgent] the last action did not take effect (seen in the "
                           "next look at the screen): %s", last.get("message", ""))

