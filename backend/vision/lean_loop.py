"""
Lean Vision Loop -- stripped-down 3-step see-think-act loop.

Replaces the 12-hop pipeline (FramePipeline -> VisionRouter -> L1/L2/L3 ->
ActionExecutor -> Verifier) with a tight loop:

    1. CAPTURE  -- async screencapture (no fork crash)
    2. THINK    -- direct Claude Vision API (no L1/L2 routing)
    3. ACT      -- pointer actions without the user's cursor (backend.core.cursor_free) + clipboard

This is Path A: get vision working reliably NOW.  When a multimodal model
is deployed on GCP (Path B), the full tiered pipeline can be re-enabled.

Usage::

    loop = LeanVisionLoop()
    result = await loop.run("Open WhatsApp and message Zach 'what's up'")

All tunables are environment-variable driven -- zero hardcoding.
"""
from __future__ import annotations

from backend.core import capture_gate
import asyncio
import base64
import io
import threading
import json
import logging
import os
import re
import sys
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Environment-driven tunables
# ---------------------------------------------------------------------------
_MAX_TURNS = int(os.environ.get("VISION_LEAN_MAX_TURNS", "10"))
_OVERALL_TIMEOUT_S = float(os.environ.get("VISION_LEAN_TIMEOUT_S", "180"))
_VISION_TIMEOUT_S = float(os.environ.get("VISION_LEAN_TIMEOUT_S", "30"))
_CAPTURE_TIMEOUT_S = float(os.environ.get("VISION_LEAN_CAPTURE_TIMEOUT_S", "5"))
_MAX_IMAGE_DIM = int(os.environ.get("VISION_LEAN_MAX_IMAGE_DIM", "1024"))
_JPEG_QUALITY = int(os.environ.get("VISION_LEAN_JPEG_QUALITY", "70"))

# --- Vision model routing ---
# 1. The Mind (local_vision_client -> J-Prime): it picks the model that sees
#    -- on this host DoubleWord's Qwen3-VL, under the Mind's own spending
#    switch -- and declares the grid that model answers positions on.
# 2. Claude: the paid fallback, only when paid_lanes.paid_lane_allowed() says so.

_TMP_DIR = os.environ.get(
    "VISION_LEAN_TMP_DIR",
    os.path.join(__import__("tempfile").gettempdir(), "claude") if sys.platform == "win32" else "/tmp/claude",
)

# --- Visual Telemetry (Principle 7: Absolute Observability) ---
# Every perception carries its frame artifact so the operator can verify
# what the agent saw without altering the host environment.
_TELEMETRY_DIR = os.environ.get(
    "VISION_TELEMETRY_DIR",
    os.path.join(_TMP_DIR, "vision_telemetry"),
)
_TELEMETRY_MAX_ARTIFACTS = int(os.environ.get("VISION_TELEMETRY_MAX_ARTIFACTS", "50"))

# --- Computer Use API (native, best accuracy for UI automation) ---
_CU_ENABLED = os.environ.get("VISION_CU_ENABLED", "true").lower() in ("true", "1", "yes")
_CU_DISPLAY_W = int(os.environ.get("VISION_CU_DISPLAY_W", "1280"))
_CU_DISPLAY_H = int(os.environ.get("VISION_CU_DISPLAY_H", "800"))


def _os_display_name() -> str:
    from backend.core.host_platform import os_display_name
    return os_display_name()


def _in_cu_frame(response: Optional[Dict[str, Any]], *, grid: Optional[int],
                 sent: Tuple[int, int]) -> Optional[Dict[str, Any]]:
    """*response*'s positions as pixels of the CU screenshot -- the frame
    every action executes in (scaled to screen points by ``_cu_scale``).

    The answering model's own frame decides: *grid* is the one its answer
    declares (``local_vision_client.VisionAnswer.grid``; Qwen3-VL's 0-1000),
    None for pixels of the image *sent*. Converted once, through the one
    converter (``local_vision_client.to_pixels``), so verification and
    execution downstream share one space. A DoubleWord Qwen3-VL answer used to
    be read as pixels of a 1280x800 image unless an env switch said otherwise
    -- and the prompt told it "pixels"."""
    if not isinstance(response, dict):
        return response
    action = response.get("next_action")
    if not isinstance(action, dict):
        return response
    from backend.vision.local_vision_client import to_pixels

    for key in ("coordinate", "coords", "start_coordinate"):
        coord = action.get(key)
        if isinstance(coord, (list, tuple)) and len(coord) >= 2:
            try:
                action[key] = list(to_pixels(float(coord[0]), float(coord[1]), grid=grid, sent=sent,
                                             target=(_CU_DISPLAY_W, _CU_DISPLAY_H)))
            except (TypeError, ValueError):
                pass
    return response


_CU_MAX_TOKENS = int(os.environ.get("VISION_CU_MAX_TOKENS", "4096"))
_CU_THINKING_BUDGET = int(os.environ.get("VISION_CU_THINKING_BUDGET", "1024"))
_CU_PRUNE_AFTER = int(os.environ.get("VISION_CU_PRUNE_SCREENSHOTS", "10"))
_CU_MAX_TURNS = int(os.environ.get("VISION_CU_MAX_TURNS", "20"))
_CU_SYSTEM = (
    "You are JARVIS, an AI assistant with REAL-TIME VISION controlling a\n"
    "macOS desktop. You can SEE the screen at 60fps. You are NOT blind.\n"
    "Look at what is on screen and act on what you see — like a human would.\n\n"

    "VISION-FIRST PRINCIPLE:\n"
    "You receive live screenshots of the desktop. LOOK at them carefully.\n"
    "If you can SEE the element you need (a contact name, a button, a field),\n"
    "click it directly. Do NOT search for things you can already see.\n"
    "Only use search bars when the target is genuinely not visible on screen.\n\n"

    "INTERACTION DISCIPLINE:\n"
    "1. ONE action at a time. Take a screenshot after EVERY action.\n"
    "2. Verify the result before moving on. If the screen didn't change as\n"
    "   expected, diagnose why and retry — don't blindly continue.\n"
    "3. Before typing ANYTHING, verify the correct field has focus (cursor\n"
    "   blinking in the right input). If unsure, click the field first.\n\n"

    "MACOS TIPS:\n"
    "- Use Cmd+Space for Spotlight to launch apps quickly.\n"
    "- After launching an app, WAIT and take a screenshot to confirm it loaded.\n\n"

    "CHAT APPS (WhatsApp, Messages, Slack, Telegram):\n"
    "1. LOOK at the screen. If the contact is visible in the chat list or\n"
    "   sidebar, click their name DIRECTLY. Do not use the search bar.\n"
    "2. Only search if the contact is NOT visible after scrolling or looking.\n"
    "3. Once the conversation is open, click the message input field at the\n"
    "   bottom. Verify the cursor is in the message field, not the search bar.\n"
    "4. Type the message. Take a screenshot to verify the text is correct.\n"
    "5. Press Return to send. Take a screenshot to confirm the message\n"
    "   appears as a sent bubble. Only then is the task complete.\n"
)



def _budget_stop(turn: int, action_log: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """A task past its soft cap (``backend.core.task_budget``) stops after the
    turn it was in -- cleanly, saying so -- rather than walking into its hard
    cap. None: carry on."""
    from backend.core import task_budget

    budget = task_budget.current()
    if budget is None or not budget.conserving or turn <= 1:
        return None
    return {"success": False, "result": "I stopped here to stay within this task's cloud budget.",
            "stopped": "task_budget_soft_cap", "turns": turn - 1, "action_log": action_log}


def task_summary(result: Dict[str, Any], elapsed_s: float = 0.0) -> Dict[str, Any]:
    """A loop result as a caller that counts steps reads it: the actions
    that were carried out, all that were tried, how each was made (by the
    pointer, a control's press, the keyboard), and why it fell short.
    NEVER raises."""
    log = [a for a in (result or {}).get("action_log") or () if isinstance(a, dict)]
    layers: Dict[str, int] = {}
    for entry in log:
        how = str(entry.get("modality") or "")
        if how:
            layers[how] = layers.get(how, 0) + 1
    success = bool((result or {}).get("success"))
    said = str((result or {}).get("result") or "")
    return {**(result or {}), "success": success,
            "steps_completed": sum(1 for a in log if a.get("result") == "success"),
            "steps_total": len(log), "layers_used": layers, "elapsed_s": round(float(elapsed_s), 2),
            "error": None if success else (said or "the vision task did not finish")}


class LeanVisionLoop:
    """Stripped-down 3-step vision loop: CAPTURE -> THINK -> ACT.

    Designed to be fast, reliable, and debuggable.  Every step logs
    clearly so failures are immediately visible.
    """

    _instance: Optional["LeanVisionLoop"] = None

    def __init__(self) -> None:
        self._screen_size: Optional[Tuple[int, int]] = None  # logical px
        # Track the downscale ratio when image exceeds _MAX_IMAGE_DIM
        self._last_coord_scale: float = 1.0
        # Computer Use coordinate scale (logical_screen / cu_display)
        self._cu_scale: Optional[Tuple[float, float]] = None
        # Visual Telemetry: monotonic perception counter
        self._perception_seq: int = 0
        # SHM direct reader (in-process SCK capture, no subprocess TCC issues)
        self._shm_reader: Any = None
        #: The SHM reader is read from a worker thread (_shm_direct): one at a time.
        self._shm_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Singleton access (matches codebase convention)
    # ------------------------------------------------------------------

    #: The size of the pictures the models are shown (pixels).
    cu_display: Tuple[int, int] = (_CU_DISPLAY_W, _CU_DISPLAY_H)

    @classmethod
    def get_instance(cls) -> "LeanVisionLoop":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def run(self, goal: str) -> Dict[str, Any]:
        """Run the vision loop until the goal is achieved or turns exhaust,
        inside the task's budget (``task_budget`` profile ``vision_task``).

        Returns a dict with keys: success, result, turns, action_log.
        """
        from backend.core import task_budget

        with task_budget.task_scope(profile="vision_task"):
            return await self._run(goal)

    async def _run(self, goal: str) -> Dict[str, Any]:
        logger.info("[LeanVision] === START === goal: %s", goal[:100])
        try:
            result = await asyncio.wait_for(
                self._loop(goal),
                timeout=_OVERALL_TIMEOUT_S,
            )
            logger.info(
                "[LeanVision] === END === success=%s turns=%s result=%s",
                result.get("success"), result.get("turns"),
                str(result.get("result", ""))[:120],
            )
            return result
        except asyncio.TimeoutError:
            logger.error(
                "[LeanVision] Overall timeout (%.0fs) exceeded for: %s",
                _OVERALL_TIMEOUT_S, goal[:80],
            )
            return {
                "success": False,
                "result": f"Overall timeout ({_OVERALL_TIMEOUT_S}s) exceeded",
                "turns": 0,
                "action_log": [],
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("[LeanVision] Unexpected error: %s", exc)
            return {
                "success": False,
                "result": f"Unexpected error: {exc}",
                "turns": 0,
                "action_log": [],
            }

    # ------------------------------------------------------------------
    # Core loop
    # ------------------------------------------------------------------

    async def _loop(self, goal: str) -> Dict[str, Any]:
        """Cascade: the agentic loop (the Mind's vision → Claude, per turn) →
        Claude Computer Use only when no model answered.

        Claude CU used to run first whenever an Anthropic key existed, ahead
        of the far cheaper DoubleWord lane. It now runs only when the agentic
        loop could not start (None) -- never after a task that already acted,
        so nothing on the desktop is done twice.
        """
        from backend.vision.loop_step import StepRunner
        try:
            steps = StepRunner(self)
        except (OSError, ValueError, KeyError) as exc:
            logger.error("[LeanVision] cannot judge progress: %s", exc)
            return {"success": False, "turns": 0, "action_log": [],
                    "result": f"I can't act on the screen: the vision loop's policy could not be read ({exc})"}
        result = await self._loop_agentic(goal, steps)
        if result is not None:
            return result

        from backend.core.paid_lanes import paid_lane_allowed

        if _CU_ENABLED and paid_lane_allowed("claude"):
            try:
                result = await self._loop_computer_use(goal, steps)
                if result is not None:
                    return result
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[LeanVision] CU API failed: %s", exc)

        return {
            "success": False,
            "result": "All vision paths exhausted (CU + Agentic)",
            "turns": 0,
            "action_log": [],
        }

    # ==================================================================
    # Agentic Fallback — reverse-engineered CU architecture for any model
    # ==================================================================

    async def _loop_agentic(self, goal: str, steps: Any) -> Optional[Dict[str, Any]]:
        """Multi-turn vision loop that mirrors Claude's CU architecture.

        Key differences from the old single-shot legacy loop:
        - VISUAL MEMORY: recent screenshots included in every prompt so the
          model can see what happened after its previous actions.
        - CU RESOLUTION: PNG at 1280x800 (not JPEG 1024).
        - CU ACTION VOCAB: full action set (double-click, drag, modifier keys).
        - CU INFRASTRUCTURE: shares capture, coords, actions, and settle time
          with the native CU path.
        - PROVIDER CASCADE: the Mind's vision → Claude (paid fallback).

        Returns result dict or None if all providers fail on turn 1.
        """
        action_log: List[Dict[str, Any]] = []
        # Visual history: list of (b64_png, annotation) — the model sees
        # recent screenshots so it can verify what happened after each action.
        frames: List[Tuple[str, str]] = []
        capture_failures = 0
        # VisionCortex scene context (injected on first turn)
        scene_context = self._get_scene_context()

        for turn in range(1, _CU_MAX_TURNS + 1):
            stop = _budget_stop(turn, action_log)
            if stop is not None:
                return stop
            turn_start = time.monotonic()
            logger.info(
                "[LeanVision:AG] --- Turn %d/%d --- goal: %s",
                turn, _CU_MAX_TURNS, goal[:60],
            )

            # ---- 1. LOOK (the picture, its windows, the target window's
            # controls) and JUDGE progress (loop_step / loop_state) ----
            looked, verdict = await steps.begin_turn()
            b64_png = looked.png if looked is not None else None
            if b64_png is None:
                capture_failures += 1
                logger.error(
                    "[LeanVision:AG] Turn %d: CAPTURE failed (%d)",
                    turn, capture_failures,
                )
                if capture_failures >= 3:
                    return {
                        "success": False,
                        "result": "Screen capture broken after 3 failures",
                        "turns": turn,
                        "action_log": action_log,
                    }
                await asyncio.sleep(1.0)
                continue
            capture_failures = 0
            if verdict.kind == "halt":
                logger.warning("[LeanVision:AG] %s", verdict.why)
                return {"success": False, "result": verdict.why, "stopped": "loop_stagnated",
                        "turns": turn, "action_log": action_log}
            hint = verdict.why if verdict.kind == "pivot" else ""

            annotation = ""
            if action_log:
                last = action_log[-1]
                annotation = (
                    f"After: {last.get('action', '?')} "
                    f"→ {last.get('result', '?')}"
                )
            frames.append((b64_png, annotation))

            # ---- 2. THINK (multi-image visual history → model cascade) ----
            response = await self._agentic_think(
                goal, frames, action_log, turn,
                scene_context=scene_context if turn == 1 else "",
                history=steps.history(), hint=hint,
            )
            if response is None:
                if turn == 1:
                    return None  # Signal: all providers failed, outer loop handles
                return {
                    "success": False,
                    "result": "All vision providers failed",
                    "turns": turn,
                    "action_log": action_log,
                }

            reasoning = response.get("reasoning", "(no reasoning)")
            logger.info(
                "[LeanVision:AG] Turn %d: THINK → %s", turn, reasoning[:120],
            )

            # Goal achieved? (multi-signal fusion)
            if response.get("goal_achieved"):
                # v308.0: Guard against claiming success when no real actions
                # actually succeeded (e.g., all clicks/types failed due to
                # missing pyautogui, but model claims done anyway).
                _real_acts = [
                    a for a in action_log
                    if a.get("action") not in ("screenshot", "wait", "cursor_position")
                ]
                _any_real_ok = any(
                    a.get("result") == "success" for a in _real_acts
                )
                if (
                    turn == 1
                    and not action_log
                    and self._goal_requires_interaction(goal)
                ):
                    logger.warning(
                        "[LeanVision:AG] Turn 1: premature goal_achieved — overriding",
                    )
                    response["goal_achieved"] = False
                elif _real_acts and not _any_real_ok:
                    logger.warning(
                        "[LeanVision:AG] Model claims done but ALL %d real "
                        "actions failed — overriding to failure",
                        len(_real_acts),
                    )
                    response["goal_achieved"] = False
                else:
                    # Fuse model confidence with verification + history signals
                    fused_ok, fused_conf = self._fuse_goal_confidence(
                        model_says_done=True,
                        model_confidence=response.get("confidence", 0.8),
                        verification_status=action_log[-1].get("verification", "") if action_log else "",
                        turn=turn,
                        action_log=action_log,
                    )
                    if fused_ok:
                        logger.info(
                            "[LeanVision:AG] === GOAL ACHIEVED turn %d (fused_conf=%.2f) ===",
                            turn, fused_conf,
                        )
                        return {
                            "success": True,
                            "result": f"Goal achieved: {goal}",
                            "turns": turn,
                            "action_log": action_log,
                            "fused_confidence": fused_conf,
                        }
                    else:
                        logger.warning(
                            "[LeanVision:AG] Model claims done but fusion rejected "
                            "(fused_conf=%.2f < threshold) — continuing",
                            fused_conf,
                        )
                        response["goal_achieved"] = False

            next_action = response.get("next_action")
            if not next_action:
                return {
                    "success": False,
                    "result": reasoning,
                    "turns": turn,
                    "action_log": action_log,
                }

            # ---- 3. ACT: admitted by the task's ledger, Accessibility first,
            # settled on evidence, judged (loop_step) ----
            action_name = next_action.get(
                "action", next_action.get("action_type", "left_click"),
            )
            params = self._translate_to_cu_params(next_action)
            acted = await steps.act(turn=turn, action=action_name, params=params,
                                    target=next_action.get("target", ""),
                                    times=next_action.get("times", 1))
            ok, err = acted.ok, (acted.said or None)
            verification = acted.verification
            elapsed = time.monotonic() - turn_start
            if acted.refused:
                action_log.append({
                    "turn": turn, "action": action_name,
                    "params": {k: v for k, v in params.items() if k != "action"},
                    "target": next_action.get("target", ""),
                    "result": f"blocked: {acted.said}",
                    "verification": "skipped", "reasoning": reasoning,
                    "elapsed_s": round(elapsed, 2),
                })
                continue  # the model reads why in the task's history next turn

            # ---- 5. SCENE WRITE-BACK (cache successful element coords) ----
            if ok and verification != "fail":
                self._write_scene_cache(action_name, params, next_action)

            action_log.append({
                "turn": turn,
                "action": action_name,
                "params": {
                    k: v for k, v in params.items() if k != "action"
                },
                "target": next_action.get("target", ""),
                "result": "success" if ok else f"error: {err}",
                "verification": verification,
                "modality": acted.modality,
                "reasoning": reasoning,
                "elapsed_s": round(elapsed, 2),
            })

            # ---- NARRATE (fire-and-forget voice feedback) ----
            asyncio.ensure_future(self._narrate_action(
                action_name, next_action.get("target", "")[:40],
                "success" if ok else f"error: {err}",
            ))

            logger.info(
                "[LeanVision:AG] Turn %d: %s → %s (%.1fs)",
                turn, action_name,
                "OK" if ok else f"FAIL: {err}",
                elapsed,
            )

        logger.warning(
            "[LeanVision:AG] Max turns (%d) exhausted", _CU_MAX_TURNS,
        )
        return {
            "success": False,
            "result": f"Max turns ({_CU_MAX_TURNS}) exhausted",
            "turns": _CU_MAX_TURNS,
            "action_log": action_log,
        }

    # ------------------------------------------------------------------
    # Agentic — multi-image THINK (provider cascade)
    # ------------------------------------------------------------------

    async def _agentic_think(
        self,
        goal: str,
        frames: List[Tuple[str, str]],
        action_log: List[Dict[str, Any]],
        turn: int,
        scene_context: str = "",
        history: str = "",
        hint: str = "",
    ) -> Optional[Dict[str, Any]]:
        """Send recent screenshots + the task's history to the vision model
        cascade (*history*: ``StepRunner.history``; *hint*: a pivot).

        Returns parsed response or None if all providers fail.
        """
        system_prompt = self._build_agentic_system_prompt()
        # Whose screen this is: what stands about the user, from the
        # command's one working context (the same reading of memory the
        # brains have). Said once, with the scene; "" outside a command.
        about_user = ""
        if turn == 1:
            from backend.core import working_context
            about_user = await working_context.about_user()
        content = self._build_agentic_content(
            goal, frames, action_log, turn, scene_context=scene_context, about_user=about_user,
            history=history, hint=hint,
        )

        # --- Provider cascade ---
        # The Mind first: it chose the model that sees (DoubleWord's
        # Qwen3-VL-235B here) and enforces the spending switch where it calls
        # it. Claude is the paid fallback, asked of the one authority
        # (paid_lanes) at call time. Each answer comes back in CU pixels.
        from backend.core.paid_lanes import paid_lane_allowed

        result = await self._agentic_ask_mind(system_prompt, content)
        if result is not None:
            return result
        if paid_lane_allowed("claude"):
            return await self._agentic_ask_claude(system_prompt, content)
        return None

    def _build_agentic_system_prompt(self) -> str:
        """System prompt that teaches CU-compatible action vocabulary.

        Positions are asked for in the answering model's OWN coordinate
        system: which one that is, is the model's declaration (the Mind's
        grid; Claude's pixels), and ``_in_cu_frame`` converts from it. A
        prompt naming a frame either contradicts a model trained on another
        or repeats what the conversion already knows.
        """
        coords = ("Give each [x, y] position the way you natively locate points in an image "
                  "([0, 0] is the top-left corner).")
        mod = "command" if sys.platform == "darwin" else "ctrl"
        return (
            f"You are JARVIS, a precise UI automation agent on {_os_display_name()}.\n\n"
            f"Screenshots are {_CU_DISPLAY_W}x{_CU_DISPLAY_H} px. {coords}\n\n"
            "AVAILABLE ACTIONS:\n"
            "- left_click: click at [x, y]\n"
            "- double_click: double-click at [x, y]\n"
            "- right_click: right-click at [x, y]\n"
            "- type: type text into the focused field (uses clipboard paste)\n"
            f"- key: press key or combo (e.g., 'return', '{mod}+l', 'super' for the OS menu)\n"
            "- scroll: scroll at [x, y], set scroll_direction + scroll_amount\n"
            "- mouse_move: move cursor to [x, y]\n"
            "- wait: pause N seconds\n\n"
            "Return ONLY a JSON object (no markdown, no explanation):\n"
            "{\n"
            '  "goal_achieved": boolean,\n'
            '  "next_action": {\n'
            '    "action": "left_click",\n'
            '    "coordinate": [x, y],\n'
            '    "text": "...",\n'
            '    "target": "human description of element",\n'
            '    "times": 1\n'
            "  },\n"
            '  "reasoning": "one-line explanation",\n'
            '  "confidence": 0.0 to 1.0\n'
            "}\n\n"
            "VISION-FIRST PRINCIPLE:\n"
            "You have REAL-TIME VISION. You can SEE the screen. LOOK at the\n"
            "screenshots carefully. If the element you need (a contact, button,\n"
            "field) is VISIBLE on screen, click it directly at its coordinates.\n"
            "Do NOT search for things you can already see.\n\n"
            "CRITICAL RULES:\n"
            "- COMPARE the screenshots — the LAST one is the CURRENT state.\n"
            "- Earlier screenshots show what the screen looked like BEFORE and "
            "AFTER your previous actions — use them to verify progress.\n"
            "- goal_achieved=true ONLY when the ENTIRE goal is satisfied AND the CURRENT "
            "screenshot itself shows it (the requested page, item or video open and in use). "
            "A blank or still-loading page, or a different site, is NOT achieved: wait or "
            "correct course.\n"
            "- What the user asks for means real content: items labelled Sponsored, Ad or "
            "Promoted are not results -- skip them (\"the first video\" is the first one that "
            "is not an ad).\n"
            "- If a previous action had no effect, try a different approach.\n"
            "- times: how many times the USER asked for this exact action (\"press Return "
            "twice\" -> 2), said with its first one and the same every time after; 1 otherwise. "
            "A send, a submit or a delete you already did is never done again beyond that.\n"
            "- Be precise with [x, y] — look carefully at element centers.\n\n"
            "CHAT APPS (WhatsApp, Messages, Slack, Telegram):\n"
            "1. LOOK at the screen. If the contact is visible in the chat list,\n"
            "   click their name directly. Do NOT use the search bar.\n"
            "2. Only search if the contact is NOT visible on screen.\n"
            "3. Click the message input field at the bottom. Verify focus.\n"
            "4. Type the message. Press Return. Verify the sent bubble.\n"
            "- goal_achieved=true ONLY when message is visibly sent.\n"
        )

    def _build_agentic_content(
        self,
        goal: str,
        frames: List[Tuple[str, str]],
        action_log: List[Dict[str, Any]],
        turn: int,
        scene_context: str = "",
        about_user: str = "",
        history: str = "",
        hint: str = "",
    ) -> list:
        """Build multi-image content with annotated screenshot history, and
        the task's own record of what it did (*history*: the causal ledger,
        the same whichever model reads it) with a pivot when progress
        stalled (*hint*)."""
        # Include last 3 screenshots for visual context (≈3K-4.5K tokens)
        recent = frames[-3:]
        offset = max(0, len(frames) - 3)

        content: list = []
        for i, (b64_png, annotation) in enumerate(recent):
            label = f"[Screenshot {offset + i + 1}"
            if annotation:
                label += f" — {annotation}"
            if i == len(recent) - 1:
                label += " — CURRENT"
            label += "]"
            content.append({"type": "text", "text": label})
            content.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": b64_png,
                },
            })

        # Action history as text (the task's ledger when there is one)
        history_lines = []
        for entry in action_log:
            t = entry.get("turn", "?")
            act = entry.get("action", "?")
            params = entry.get("params", {})
            result = entry.get("result", "?")
            coord = params.get("coordinate", "")
            text = params.get("text", "")
            parts = [f"Turn {t}: {act}"]
            if coord:
                parts.append(f"at {coord}")
            if text:
                parts.append(f"text='{text[:30]}'")
            verification = entry.get("verification", "")
            parts.append(f"→ {result}")
            if verification and verification not in ("skipped", "success"):
                parts.append(f"[verify: {verification}]")
            history_lines.append("  " + " ".join(parts))
        history = history or (
            "\n".join(history_lines) if history_lines
            else "  (first turn — no prior actions)"
        )

        context_line = ""
        if scene_context:
            context_line = f"SCENE CONTEXT: {scene_context}\n\n"
        if about_user:
            # Context for reading the screen, not a second goal.
            context_line += ("ABOUT THE USER (to understand the goal by; do nothing because of it):\n"
                             f"{about_user}\n\n")

        # Said plainly, not left to a "[verify: fail]" tag the model skims
        # past: what stalled, and which ways of acting remain (loop_state).
        no_effect_line = f"{hint}\n\n" if hint else ""

        user_text = (
            f"GOAL: {goal}\n\n"
            f"{context_line}"
            f"TURN: {turn}/{_CU_MAX_TURNS}\n\n"
            f"ACTION HISTORY:\n{history}\n\n"
            f"{no_effect_line}"
            "The screenshots above show your screen. The LAST is current.\n"
            "Analyze what you see and return the next action as JSON."
        )
        content.append({"type": "text", "text": user_text})
        return content

    @staticmethod
    def _translate_to_cu_params(next_action: dict) -> dict:
        """Translate agentic response to CU-compatible action params."""
        params: Dict[str, Any] = {}
        action = next_action.get(
            "action", next_action.get("action_type", "left_click"),
        )
        params["action"] = action

        # Handle both "coordinate" and legacy "coords" keys
        coord = next_action.get("coordinate", next_action.get("coords"))
        if coord:
            params["coordinate"] = coord

        for key in ("text", "scroll_direction", "scroll_amount", "duration"):
            if key in next_action:
                params[key] = next_action[key]
        return params

    # ------------------------------------------------------------------
    # Agentic — provider adapters (multi-image capable)
    # ------------------------------------------------------------------

    async def _agentic_ask_claude(
        self, system_prompt: str, content: list,
    ) -> Optional[Dict[str, Any]]:
        """Claude Vision with multi-image content, through the one paid-call
        seam: the model the policy names for "hands_vision" (a cheaper one
        while the task conserves), the switches, the day's cap and the task's."""
        from backend.core import frame_gate, voice_brain_lane

        try:
            raw = await asyncio.wait_for(  # the paid seam sends no picture the screen gate did not clear
                voice_brain_lane.claude_message(
                    "hands_vision", frame_gate.require_payload_egress("computer_use", [{"role": "user", "content": content}]),
                    max_tokens=2048, system=system_prompt),
                timeout=45,
            )
            logger.info("[LeanVision:AG] THINK via Claude (hands_vision)")
            # Claude answers in pixels of the images sent: CU screenshots.
            return _in_cu_frame(self._parse_response(raw), grid=None,
                                sent=(_CU_DISPLAY_W, _CU_DISPLAY_H))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[LeanVision:AG] Claude error: %s", exc)
            return None

    # ------------------------------------------------------------------
    # Agentic — the Mind's vision
    # ------------------------------------------------------------------

    async def _agentic_ask_mind(
        self, system_prompt: str, content: list,
    ) -> Optional[Dict[str, Any]]:
        """The Mind's vision (``local_vision_client``: J-Prime picks the model
        and declares its grid). None when it cannot see or did not answer."""
        from backend.vision.local_vision_client import get_local_vision_client

        local = get_local_vision_client()
        if not local.enabled:
            return None
        parts: list = []
        sent: Tuple[int, int] = (_CU_DISPLAY_W, _CU_DISPLAY_H)
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "image":
                part, sent = await asyncio.to_thread(
                    local.encode, base64.b64decode(item["source"]["data"]))
                parts.append(part)
            elif item.get("type") == "text":
                parts.append({"type": "text", "text": item["text"]})
        messages = [{"role": "system", "content": system_prompt},
                    {"role": "user", "content": parts}]
        # The loop acts on the user's desktop because the user asked: a person
        # is waiting, so J-Prime may swap an idle primary out to admit vision.
        answer = await local.chat(messages, max_tokens=2048, priority="foreground")
        if not answer.ok:
            logger.warning("[LeanVision:AG] the Mind's vision (%s) failed: %s", local.model, answer.error)
            return None
        logger.info("[LeanVision:AG] THINK via the Mind (%s, grid=%s, %.0fms)",
                    answer.model, answer.grid, answer.latency_ms)
        return _in_cu_frame(self._parse_response(answer.text), grid=answer.grid, sent=sent)

    # ------------------------------------------------------------------
    # Agentic — ActionVerifier integration
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Agentic — L1 Scene Graph write-back
    # ------------------------------------------------------------------

    def _write_scene_cache(
        self, action: str, params: dict, next_action: dict,
    ) -> None:
        """Write successful element + coords to KnowledgeFabric scene graph."""
        target = next_action.get("target", "")
        coord = params.get("coordinate")
        if not target or not coord:
            return

        try:
            # The loop's own fabric, made once.
            if getattr(self, "_knowledge_fabric", None) is None:
                from backend.knowledge.fabric import KnowledgeFabric
                self._knowledge_fabric = KnowledgeFabric()
            fabric = self._knowledge_fabric
            entity_id = f"kg://scene/element/{target.lower().replace(' ', '_')[:50]}"
            fabric.write(
                entity_id,
                {
                    "target": target,
                    "coordinates": coord,
                    "action": action,
                    "timestamp": time.time(),
                },
                ttl_seconds=30,  # Cache for 30s (UI can change)
            )
            logger.debug("[LeanVision:AG] Scene cache: %s → %s", target[:30], coord)
        except Exception:
            pass  # Non-critical — don't block on cache failure

    # ------------------------------------------------------------------
    # Agentic — VisionCortex scene context
    # ------------------------------------------------------------------

    @staticmethod
    def _get_scene_context() -> str:
        """Query VisionCortex for current foreground app / scene state."""
        try:
            from backend.vision.realtime.vision_cortex import VisionCortex
            cortex = VisionCortex.get_instance() if hasattr(VisionCortex, "get_instance") else None
            if cortex is None:
                return ""
            # Try to get the current foreground app
            if hasattr(cortex, "_current_app") and cortex._current_app:
                return f"Foreground app: {cortex._current_app}"
            if hasattr(cortex, "_last_scene_summary") and cortex._last_scene_summary:
                return cortex._last_scene_summary[:200]
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------------
    # Agentic — PrecheckGate (idempotency + freshness + risk)
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Agentic — NarrationEngine (voice feedback during automation)
    # ------------------------------------------------------------------

    async def _narrate_action(
        self, action_name: str, target: str, result: str,
    ) -> None:
        """Fire-and-forget voice narration of vision actions.

        Non-blocking — narration failure never blocks the vision loop.
        Uses Ghost Hands NarrationEngine if available, falls back to safe_say.
        """
        try:
            from backend.ghost_hands.narration_engine import NarrationEngine
            engine = NarrationEngine.get_instance()
            if engine and engine._is_running:
                if result.startswith("error"):
                    await engine.narrate_error(
                        f"Action failed: {action_name} on {target}",
                    )
                else:
                    await engine.narrate_action(
                        f"{action_name} on {target}",
                    )
                return
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Agentic — Fusion (multi-signal goal_achieved confidence)
    # ------------------------------------------------------------------

    @staticmethod
    def _fuse_goal_confidence(
        model_says_done: bool,
        model_confidence: float,
        verification_status: str,
        turn: int,
        action_log: List[Dict[str, Any]],
    ) -> Tuple[bool, float]:
        """Multi-signal fusion for goal_achieved decisions.

        Combines model confidence with verification signals and action
        history to produce a calibrated (achieved, confidence) tuple.
        Prevents premature goal_achieved claims.
        """
        if not model_says_done:
            return False, 0.0

        confidence = model_confidence

        # Penalty: if last action verification failed, distrust goal_achieved
        if action_log:
            last_verify = action_log[-1].get("verification", "")
            if last_verify == "fail":
                confidence *= 0.5
            elif last_verify == "success":
                confidence *= 1.1  # boost

        # Penalty: very early goal_achieved is suspicious
        if turn <= 2 and len(action_log) < 2:
            confidence *= 0.6

        # Penalty: no successful actions at all
        successful = sum(
            1 for e in action_log if e.get("result") == "success"
        )
        if successful == 0:
            confidence *= 0.3

        confidence = min(confidence, 1.0)

        # Only accept if fused confidence is above threshold
        threshold = float(os.environ.get("VISION_GOAL_CONFIDENCE_THRESHOLD", "0.5"))
        return confidence >= threshold, confidence

    # ==================================================================
    # Computer Use API — native multi-turn agent loop
    # ==================================================================

    async def _loop_computer_use(self, goal: str, steps: Any) -> Optional[Dict[str, Any]]:
        """Native Claude Computer Use agent loop (multi-turn, highest accuracy).

        Returns a result dict on success/failure, or ``None`` to signal
        that the caller should fall back to the legacy loop.
        """
        # Through the one paid-call seam: the model, the tool version and its
        # beta from the policy's "computer_use" entry; the switches, the day's
        # cap and the task's. (The loop had its own client and model here.)
        from backend.core import frame_gate, voice_brain_lane
        from backend.vision import computer_use_protocol
        try:
            spec = voice_brain_lane.job_spec("computer_use")
            protocol = computer_use_protocol.for_spec(spec)   # the tool version the policy names
        except (voice_brain_lane.BrainFault, ValueError) as fault:
            logger.info("[LeanVision:CU] computer use is not available: %s", fault)
            return None
        tools: list = protocol.tools(_CU_DISPLAY_W, _CU_DISPLAY_H)
        # The screen before the first action: each step is judged against
        # the state it was taken in, the first one too.
        await steps.look()

        messages: list = [{"role": "user", "content": goal}]
        action_log: List[Dict[str, Any]] = []

        for turn in range(1, _CU_MAX_TURNS + 1):
            stop = _budget_stop(turn, action_log)
            if stop is not None:
                return stop
            logger.info("[LeanVision:CU] --- Turn %d/%d ---", turn, _CU_MAX_TURNS)

            try:
                extra: Dict[str, Any] = {"tools": tools}
                if _CU_THINKING_BUDGET > 0:
                    extra["thinking"] = {
                        "type": "enabled",
                        "budget_tokens": _CU_THINKING_BUDGET,
                    }

                response = await asyncio.wait_for(
                    voice_brain_lane.claude_request("computer_use", {  # each resent screenshot cleared again
                        "system": _CU_SYSTEM, "messages": frame_gate.require_payload_egress("computer_use", messages)},
                        max_tokens=_CU_MAX_TOKENS, **extra),
                    timeout=60,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("[LeanVision:CU] API error turn %d: %s", turn, exc)
                if turn == 1:
                    return None  # Signal fallback to legacy
                return {
                    "success": False,
                    "result": f"Computer Use API error on turn {turn}: {exc}",
                    "turns": turn,
                    "action_log": action_log,
                }

            # Append Claude's full response (including thinking blocks)
            messages.append({"role": "assistant", "content": response.content})

            # The actions Claude asked for, as this tool version says them
            calls = protocol.calls(response.content)

            # If no tool calls, Claude considers the task done
            if not calls:
                text_parts = []
                for b in response.content:
                    if getattr(b, "type", None) == "text":
                        text_parts.append(b.text)
                summary = " ".join(text_parts)
                logger.info(
                    "[LeanVision:CU] Task complete on turn %d: %s",
                    turn, summary[:120],
                )

                # v308.0: Action-based success detection.  The old keyword
                # matcher ("sent", "done", …) produced false positives when
                # Claude described a *hypothetical* plan containing those
                # words.  Instead, success requires that at least one REAL
                # action (not screenshot/wait/cursor_position) actually
                # succeeded during the session.
                _real_actions = [
                    a for a in action_log
                    if a.get("action") not in ("screenshot", "wait", "cursor_position")
                ]
                _any_real_succeeded = any(
                    a.get("result") == "success" for a in _real_actions
                )

                summary_lower = summary.lower()
                _failure_signals = any(
                    phrase in summary_lower
                    for phrase in (
                        "unable to", "can't", "cannot", "couldn't",
                        "not able to", "failed to", "unresponsive",
                        "would do", "here's what i",
                    )
                )

                if _failure_signals or not _any_real_succeeded:
                    success = False
                    logger.warning(
                        "[LeanVision:CU] Overriding to failure: "
                        "failure_signals=%s real_actions_succeeded=%s",
                        _failure_signals, _any_real_succeeded,
                    )
                else:
                    success = True

                return {
                    "success": success,
                    "result": summary or f"Goal completed: {goal}",
                    "turns": turn,
                    "action_log": action_log,
                }

            # Process each tool call
            tool_results: list = []
            for call in calls:
                if call.refusal:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": call.refusal,
                        "is_error": True,
                    })
                    continue

                action = call.action
                logger.info(
                    "[LeanVision:CU] Turn %d: %s %s",
                    turn, action,
                    str({k: v for k, v in call.params.items() if k != "action"})[:100],
                )

                # Admitted, carried out, settled and judged (loop_step): the
                # point is its target, as the tool names none.
                point = call.params.get("coordinate")
                acted = await steps.act(turn=turn, action=action, params=dict(call.params),
                                        target=f"the point {list(point)}" if point else "")
                ok, err = acted.ok, (acted.said or None)
                after = acted.after if acted.after is not None else await steps.look()
                b64_png = after.png if after is not None else None

                if acted.refused:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": f"Not done: {acted.said}",
                        "is_error": True,
                    })
                elif b64_png is None:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": "Error: Screenshot capture failed.",
                        "is_error": True,
                    })
                elif not ok:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": [
                            {"type": "text", "text": f"Error: {action} failed: {err}"},
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": b64_png,
                                },
                            },
                        ],
                    })
                else:
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": call.id,
                        "content": [
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/png",
                                    "data": b64_png,
                                },
                            },
                        ],
                    })

                action_log.append({
                    "turn": turn,
                    "action": action,
                    "params": {
                        k: v for k, v in call.params.items() if k != "action"
                    },
                    "result": (f"blocked: {acted.said}" if acted.refused
                               else "success" if ok else f"error: {err}"),
                    "verification": acted.verification,
                    "modality": acted.modality,
                })

            # Judged as the agentic turns are: one pivot, then a halt.
            _looked, verdict = await steps.begin_turn()
            if verdict.kind == "halt":
                logger.warning("[LeanVision:CU] %s", verdict.why)
                return {"success": False, "result": verdict.why, "stopped": "loop_stagnated",
                        "turns": turn, "action_log": action_log}
            if verdict.kind == "pivot":
                tool_results.append({"type": "text", "text": verdict.why})
            messages.append({"role": "user", "content": tool_results})
            self._prune_cu_screenshots(messages)

        return {
            "success": False,
            "result": f"Max turns ({_CU_MAX_TURNS}) exhausted",
            "turns": _CU_MAX_TURNS,
            "action_log": action_log,
        }

    # ------------------------------------------------------------------
    # Visual Telemetry (Principle 7: Absolute Observability)
    # ------------------------------------------------------------------
    # Every perception saves the exact frame the agent reasoned over.
    # The operator verifies OCR/model output against that artifact —
    # no host freezing, no temporal guessing.

    def _emit_perception_artifact(
        self, b64_png: str, source: str,
    ) -> Optional[str]:
        """Save the exact frame the agent perceived. Returns artifact path.

        Args:
            b64_png: The base64-encoded PNG the agent will reason over.
            source: Capture source identifier (shm_direct, stream_started, screencapture).

        Returns:
            Absolute path to the saved artifact, or None on failure.
        """
        try:
            os.makedirs(_TELEMETRY_DIR, exist_ok=True)
            self._perception_seq += 1
            epoch_ms = int(time.time() * 1000)
            filename = f"{epoch_ms}_p{self._perception_seq:04d}.png"
            artifact_path = os.path.join(_TELEMETRY_DIR, filename)
            latest_path = os.path.join(_TELEMETRY_DIR, "vision_last_perception.png")

            raw = base64.b64decode(b64_png)

            # Atomic write: tmp → rename
            tmp_artifact = artifact_path + ".tmp"
            with open(tmp_artifact, "wb") as f:
                f.write(raw)
            os.replace(tmp_artifact, artifact_path)

            # Update latest pointer (atomic)
            tmp_latest = latest_path + ".tmp"
            with open(tmp_latest, "wb") as f:
                f.write(raw)
            os.replace(tmp_latest, latest_path)

            # Prune old artifacts beyond the rolling window
            self._prune_perception_artifacts()

            # Emit to TelemetryBus (non-blocking, optional)
            self._emit_perception_envelope(artifact_path, source)

            logger.info(
                "[VisionTelemetry] #%d | source=%s | %s",
                self._perception_seq, source, artifact_path,
            )
            return artifact_path

        except Exception as exc:
            logger.debug("[VisionTelemetry] artifact save failed: %s", exc)
            return None

    def _prune_perception_artifacts(self) -> None:
        """Keep only the last N timestamped perception PNGs."""
        try:
            entries = sorted(
                f for f in os.listdir(_TELEMETRY_DIR)
                if f.endswith(".png")
                and not f.startswith("vision_last_perception")
                and not f.endswith(".tmp")
            )
            for stale in entries[:-_TELEMETRY_MAX_ARTIFACTS]:
                try:
                    os.unlink(os.path.join(_TELEMETRY_DIR, stale))
                except OSError:
                    pass
        except OSError:
            pass

    def _emit_perception_envelope(
        self, artifact_path: str, source: str,
    ) -> None:
        """Emit a vision.perception@1.0.0 envelope to the TelemetryBus."""
        try:
            from backend.core.telemetry_contract import (
                TelemetryEnvelope,
                get_telemetry_bus,
            )
            envelope = TelemetryEnvelope.create(
                event_schema="vision.perception@1.0.0",
                source="lean_vision_loop",
                trace_id=str(uuid.uuid4()),
                span_id=f"perception-{self._perception_seq}",
                partition_key="vision",
                payload={
                    "perception_seq": self._perception_seq,
                    "artifact_path": artifact_path,
                    "capture_source": source,
                    "capture_epoch_ms": int(time.time() * 1000),
                },
            )
            get_telemetry_bus().emit(envelope)
        except Exception:
            pass  # TelemetryBus unavailable — observability degrades, agent continues

    # ------------------------------------------------------------------
    # Computer Use — screenshot capture (PNG at CU display resolution)
    # ------------------------------------------------------------------

    async def capture_screen(self) -> Optional[str]:
        """The current screen as base64 PNG (CU display size), through the
        same platform capture cascade the loop sees with; None if it failed.
        A stage of the turn it serves (core.turn_trace)."""
        from backend.core import turn_trace

        async with turn_trace.span("screen.capture"):
            return await self._capture_cu_screenshot()

    #: The windows on the screen when the last picture was taken
    #: (``cursor_free.look``): handed back with every pointer action read off
    #: that picture, so a window that moved since is refused, not clicked.
    _seen: Optional[list] = None

    async def _capture_cu_screenshot(self) -> Optional[str]:
        """The picture the model is shown, and -- taken with it -- the
        windows on the screen at that moment (``_seen``).

        While a field this request typed a secret into may be on screen, the
        picture is taken with that field masked out of it, exactly
        (``capture_mask``); when that cannot be done it is still the loop's
        to judge progress by, but it is neither cleared to leave the Mac nor
        written to disk."""
        from backend.core import cursor_free
        from backend.vision import capture_mask

        png, cleared = await capture_mask.capture(self._capture_cu_png, self._capture_geometry)
        self._seen = await cursor_free.look() if png else None
        if png and cleared:
            self._emit_perception_artifact(png, self._capture_source or "capture")
        return png

    #: Where a window's settle is watched from (``settle_source``), made once.
    _settle_from: Any = None

    def settle_source(self) -> Any:
        """Where the windows this loop acts in are seen settling
        (``window_settle.Source``): the main display's capture stream -- the
        ring its pictures are read from first (``_try_shm_direct``) --
        started on demand by the one owner of that stream (VisionActivator).
        None off macOS."""
        if sys.platform != "darwin":
            return None
        if self._settle_from is None:
            from backend.vision import window_settle
            from backend.vision.vision_activator import VisionActivator

            self._settle_from = window_settle.main_display_source(
                ensure=VisionActivator.get_instance().ensure_vision)
        return self._settle_from

    def _capture_geometry(self) -> Optional["CaptureGeometry"]:
        """Where the last capture is: the main display, in points, as the
        picture's pixels (``capture_geometry``). None when the screen's size
        in points is not known -- a mask is then not drawn by a guess."""
        from backend.vision.capture_geometry import CaptureGeometry

        width, height = self._get_logical_screen_size()
        if width <= 0 or height <= 0:
            return None
        display = 0
        try:
            import Quartz
            display = int(Quartz.CGMainDisplayID())
        except Exception:  # noqa: BLE001 -- informative only
            pass
        return CaptureGeometry(display_id=display, origin=(0.0, 0.0), size=(float(width), float(height)),
                               pixels=(_CU_DISPLAY_W, _CU_DISPLAY_H))

    #: Which capture tier took the last picture (for its perception artifact).
    _capture_source: str = ""

    def _as_seen(self) -> Dict[str, Any]:
        """``seen=`` for an action at a point read off the last picture
        (nothing when no look was taken with it)."""
        return {"seen": self._seen} if self._seen is not None else {}

    async def _capture_cu_png(self) -> Optional[str]:
        """Capture screen as PNG at CU display resolution.

        Capture cascade (fastest first, in-process first):
        1. SHM ring buffer direct read (VisionActivator's SCK)  — sub-10ms
        2. The same stream, started by its one owner (VisionActivator),
           then tier 1 again once its first frame is there
        3. screencapture subprocess                              — ~200ms

        v308.0: Added SHM direct read at tier 1.  When JARVIS runs as a
        launchd agent (PPID=1), subprocess-based capture (tiers 2-3)
        fails because the child process inherits a different TCC context
        that lacks Screen Recording permission.  SHM is in-process — it
        reads from the ScreenCaptureKit pipeline that VisionActivator
        starts, which has the correct TCC grant.

        Windows has none of the macOS tiers (SCK shared memory, Quartz,
        screencapture); it captures in-process with ImageGrab.
        """
        if sys.platform == "win32":
            result = await self._imagegrab_capture()
            if result is not None:
                self._capture_source = "imagegrab"
            return result

        # --- Tier 1: SHM direct read (in-process, SCK-backed) ---
        result = await self._shm_direct()
        if result is not None:
            self._capture_source = "shm_direct"
            return result

        # --- Tier 2: the stream started by its one owner, then tier 1 again ---
        result = await self._start_stream_and_read()
        if result is not None:
            self._capture_source = "stream_started"
            return result

        # --- Tier 3: screencapture subprocess (last resort) ---
        result = await self._screencapture_fallback()
        if result is not None:
            self._capture_source = "screencapture"
        return result

    async def _shm_direct(self) -> Optional[str]:
        """:meth:`_try_shm_direct` off the event loop: a full frame resized
        (LANCZOS) and encoded as PNG -- 0.5 s on the loop under memory
        pressure (live 2026-11-30, "what's happening in the video")."""
        def locked() -> Optional[str]:
            with self._shm_lock:                # one reader, one read at a time (threads)
                return self._try_shm_direct()
        return await asyncio.to_thread(locked)

    def _try_shm_direct(self) -> Optional[str]:
        """Read latest frame directly from the SHM ring buffer.

        The SHM segment is written by ScreenCaptureKit (via FramePipeline
        or the native C++ capture path). Reading is in-process — no
        subprocess spawn, no TCC inheritance issue.  This is the
        structural fix for launchd-launched JARVIS where subprocess-based
        capture fails due to macOS TCC permission inheritance.
        """
        try:
            from backend.vision.shm_frame_reader import ShmFrameReader
        except ImportError:
            return None

        if self._shm_reader is None:
            reader = ShmFrameReader()
            if not reader.open():
                return None
            self._shm_reader = reader

        try:
            # What the screen shows NOW: the stream writes only frames that
            # changed, so on a still screen the newest committed frame is
            # still current -- trusted while the stream is readable (its
            # supervisor's phase where this process owns the stream, else its
            # own state); one paused, recovering or ended is not read.
            from backend.vision import stream_supervisor
            from backend.vision.shm_frame_reader import SHM_NAME
            supervisor = stream_supervisor.of(SHM_NAME)
            if supervisor is not None:
                if not supervisor.readable:
                    return None
            elif self._shm_reader.stream_state() != "active":
                return None
            frame, counter = self._shm_reader.read_current(rgb=True)
            if frame is None:
                return None

            from PIL import Image

            img = Image.fromarray(frame)
            if img.mode != "RGB":
                img = img.convert("RGB")

            # Track coordinate scale
            logical_w, logical_h = self._get_logical_screen_size()
            if logical_w > 0 and logical_h > 0:
                self._cu_scale = (
                    logical_w / _CU_DISPLAY_W,
                    logical_h / _CU_DISPLAY_H,
                )
            else:
                self._cu_scale = (
                    img.width / _CU_DISPLAY_W,
                    img.height / _CU_DISPLAY_H,
                )

            img = img.resize(
                (_CU_DISPLAY_W, _CU_DISPLAY_H), Image.Resampling.LANCZOS,
            )
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            logger.debug("[LeanVision:SHM] Frame from SHM direct read (sub-10ms)")
            return base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as exc:
            logger.debug("[LeanVision:SHM] SHM read failed: %s", exc)
            return None

    async def _start_stream_and_read(self) -> Optional[str]:
        """Tier 2: the main display's capture stream -- the one tier 1 reads
        -- started by its one owner (``VisionActivator.ensure_vision``), then
        read again once its first frame is in the ring: asked again and again
        on evidence (``adaptive_poll.until``), never a fixed wait, bounded by
        the policy (``vision_loop.stream_start``).

        This replaced the frame server (``frame_server.py``), a second capture
        process writing JPEGs to a shared folder (Ferrari PR2-3,
        reports/ferrari-pr2-audit-2026-11-25.md §5a): under launchd its
        child lacked the Screen Recording grant anyway, and the stream is
        in-process, with the right grant. A capture is a task the user asked
        for, so starting the stream for it is not a read starting a process.
        None -- tier 3 -- when the policy does not say how long to wait, the
        stream cannot start, or no frame comes in time."""
        from backend.core import policy_file
        from backend.core.adaptive_poll import until
        from backend.vision.vision_activator import VisionActivator

        try:
            declared = dict(policy_file.section("vision_loop").get("stream_start") or {})
            wait_s, first_s = float(declared["first_frame_wait_s"]), float(declared["first_ask_s"])
            if not (wait_s > 0 and first_s > 0):
                raise ValueError("not positive")
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("[LeanLoop] vision_loop.stream_start (first_frame_wait_s, first_ask_s) is not in "
                           "the policy (%s): the stream is not started for a capture", exc)
            return None
        if not await VisionActivator.get_instance().ensure_vision():
            logger.info("[LeanLoop] the capture stream could not be started: screencapture next")
            return None

        async def first_frame() -> Optional[str]:
            return await self._shm_direct()

        found = await until(first_frame, budget_s=wait_s, first_pause_s=first_s)
        if found is None:
            logger.info("[LeanLoop] the capture stream started but gave no frame within %.1fs", wait_s)
        return found

    def _encode_cu_frame(self, img: Any) -> str:
        """Resize a full-screen capture to the CU display and set ``_cu_scale``.

        The model reasons in CU pixels; ``_cu_scale`` maps them back to the
        coordinate space pointer actions are posted in (global points).
        """
        from PIL import Image

        if img.mode != "RGB":
            img = img.convert("RGB")
        logical_w, logical_h = self._get_logical_screen_size()
        if logical_w > 0 and logical_h > 0:
            self._cu_scale = (logical_w / _CU_DISPLAY_W, logical_h / _CU_DISPLAY_H)
        else:
            cap_w, cap_h = img.size
            self._cu_scale = (cap_w / _CU_DISPLAY_W, cap_h / _CU_DISPLAY_H)
        img = img.resize((_CU_DISPLAY_W, _CU_DISPLAY_H), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return base64.b64encode(buf.getvalue()).decode("ascii")

    async def _imagegrab_capture(self) -> Optional[str]:
        """Windows: capture the primary display in-process via PIL ImageGrab.

        GDI capture of the interactive session (under Remote Desktop, the
        RDP session's desktop). pyautogui makes the process DPI-aware, so the
        grab and the click space are both physical pixels of the primary
        monitor -- the space ``_cu_scale`` maps into.
        """
        try:
            from PIL import ImageGrab

            img = await asyncio.wait_for(
                asyncio.to_thread(ImageGrab.grab), timeout=_CAPTURE_TIMEOUT_S,
            )
            # Resize + PNG encode + base64 of a full screen is CPU work: off the loop.
            from backend.core.async_offload import call_off_loop
            return await call_off_loop(self._encode_cu_frame, img)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("[LeanVision:CU] ImageGrab capture error: %s", exc)
            return None

    def _encode_cu_file(self, path: str) -> str:
        """:meth:`_encode_cu_frame` of the PNG at *path* -- read, decoded,
        resized and encoded on the calling thread (an offload worker)."""
        from PIL import Image

        with Image.open(path) as img:
            return self._encode_cu_frame(img)

    @staticmethod
    def _discard_file(path: str) -> None:
        """Remove *path*; gone already is fine."""
        try:
            os.unlink(path)
        except OSError:
            pass

    async def _screencapture_fallback(self) -> Optional[str]:
        """Fallback: capture via screencapture subprocess (~200ms).

        Everything but the capture's own child runs off the event loop: the
        file's folder, the PNG's read, decode, LANCZOS resize, re-encode and
        base64 (``_encode_cu_file``), and its removal -- a full-screen frame
        is CPU work the loop held during turns (2026-11-25 22:26:23)."""
        from backend.core.async_offload import call_off_loop

        tmp_path = os.path.join(_TMP_DIR, f"cu_{uuid.uuid4().hex[:8]}.png")

        try:
            await call_off_loop(os.makedirs, _TMP_DIR, exist_ok=True)
            proc = await asyncio.create_subprocess_exec(
                capture_gate.screencapture(), "-x", "-m", "-C", tmp_path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            rc = await asyncio.wait_for(proc.wait(), timeout=_CAPTURE_TIMEOUT_S)
            if rc != 0:
                logger.error("[LeanVision:CU] screencapture exit code %d", rc)
                return None

            return await call_off_loop(self._encode_cu_file, tmp_path)

        except asyncio.TimeoutError:
            logger.error("[LeanVision:CU] screencapture timed out")
            return None
        except Exception as exc:
            logger.error("[LeanVision:CU] capture error: %s", exc)
            return None
        finally:
            try:
                await call_off_loop(self._discard_file, tmp_path)
            except Exception:  # noqa: BLE001 -- a leftover temp file is harmless
                pass

    # ------------------------------------------------------------------
    # Computer Use — coordinate mapping
    # ------------------------------------------------------------------

    def _cu_to_screen(self, coord) -> Tuple[int, int]:
        """Convert CU pixel coordinates to actual screen coordinates."""
        if not coord or len(coord) < 2:
            return (0, 0)
        x, y = float(coord[0]), float(coord[1])
        if self._cu_scale:
            return (int(x * self._cu_scale[0]), int(y * self._cu_scale[1]))
        return (int(x), int(y))

    # ------------------------------------------------------------------
    # Computer Use — action execution (full vocabulary)
    # ------------------------------------------------------------------

    async def _execute_cu_action(
        self, action: str, params: dict,
    ) -> Tuple[bool, Optional[str]]:
        """Execute a Computer Use action. Returns (success, error_msg).

        A pointer action (click, scroll, drag) is made without the user's
        cursor (``backend.core.cursor_free``): posted to the app whose window
        is at the point, never into the hardware event stream. Keys and
        typing go to the app in front (``cursor_free.key`` / ``enter_text``).
        """
        try:
            if action in ("screenshot", "cursor_position"):
                return True, None

            coord = params.get("coordinate")
            sx, sy = self._cu_to_screen(coord) if coord else (0, 0)

            if action in (
                "left_click", "right_click", "middle_click",
                "double_click", "triple_click",
            ):
                return await self._cu_click(sx, sy, action, params.get("text"))
            elif action == "scroll":
                direction = params.get("scroll_direction", "down")
                amount = params.get("scroll_amount", 3)
                return await self._cu_scroll(sx, sy, direction, amount)
            elif action == "mouse_move":
                return await self._cu_mouse_move(sx, sy)
            elif action == "left_click_drag":
                start = params.get("start_coordinate", coord)
                s_sx, s_sy = (
                    self._cu_to_screen(start) if start else (sx, sy)
                )
                return await self._cu_drag(s_sx, s_sy, sx, sy)
            elif action in ("left_mouse_down", "left_mouse_up"):
                return await self._cu_mouse_button(action, sx, sy)

            # --- Keys and typing: to the app in front, without the pointer ---
            if action == "type":
                return await self._cu_type(params.get("text", ""))
            elif action == "key":
                return await self._cu_key(params.get("text", ""))
            elif action == "wait":
                dur = min(float(params.get("duration", 1)), 5)
                await asyncio.sleep(dur)
                return True, None
            elif action == "hold_key":
                # The worker presses and releases; a key held down for a while
                # is not one it posts. Said, never done another way.
                return False, "holding a key down is not something JARVIS can do without the real keyboard"
            else:
                return False, f"Unsupported action: {action}"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            return False, str(exc)

    async def _cursor_free(self, what: str, done: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        """*done* (``cursor_free``'s answer) as this loop's ``(success, error)``."""
        from backend.core import cursor_free

        ok, said = cursor_free.outcome(done)
        if ok:
            logger.info("[LeanVision:CU] %s via %s%s", what, done.get("how") or "the worker",
                        f" ({said})" if said else "")
            return True, None
        logger.info("[LeanVision:CU] %s not done: %s", what, said)
        return False, said

    async def _cu_click(
        self, x: int, y: int, action: str, modifier: Optional[str] = None,
    ) -> Tuple[bool, Optional[str]]:
        """A click variant at a screen point, without the user's cursor."""
        from backend.core import cursor_free

        count = {"double_click": 2, "triple_click": 3}.get(action, 1)
        button = (
            "right" if action == "right_click"
            else "middle" if action == "middle_click"
            else "left"
        )
        done = await cursor_free.click(
            (x, y), button=button, count=count,
            modifiers=[self._map_cu_key(modifier)] if modifier else (), **self._as_seen(),
        )
        return await self._cursor_free(f"{action} ({x}, {y})", done)

    async def _cu_type(self, text: str) -> Tuple[bool, Optional[str]]:
        """Type *text* where the cursor is (``cursor_free.enter_text``): never
        through the clipboard -- it pasted, and left the user's clipboard
        holding what JARVIS typed. The text is not logged."""
        if not text:
            return True, None
        from backend.core import cursor_free

        done = await cursor_free.enter_text(text)
        logger.info("[LeanVision:CU] typed %d character(s) (%s)", len(text), done.get("how") or done.get("error"))
        return bool(done.get("ok")), (None if done.get("ok") else str(done.get("error") or "not typed"))

    async def _cu_key(self, key_combo: str) -> Tuple[bool, Optional[str]]:
        """Press a key or combination ('Return', 'ctrl+s') for the app whose
        window is in front (``cursor_free.key``): keyboard events posted to
        that app's process, never the pointer, refused while locked."""
        from backend.core import cursor_free
        from backend.vision.loop_state import target_window

        if not key_combo:
            return False, "Empty key"
        window = target_window(self._seen)
        pid = window.get("pid") if window else None
        done = await cursor_free.key(key_combo, pid=int(pid) if isinstance(pid, int) and pid > 0 else None)
        return await self._cursor_free(f"key {key_combo!r}", done)

    async def _cu_scroll(
        self, x: int, y: int, direction: str, amount: int,
    ) -> Tuple[bool, Optional[str]]:
        """Scroll at a screen point: the cursor is not moved to it."""
        from backend.core import cursor_free

        done = await cursor_free.scroll((x, y), direction=str(direction or "down"), amount=int(amount),
                                        **self._as_seen())
        return await self._cursor_free(f"scroll {direction} {amount} at ({x}, {y})", done)

    async def _cu_mouse_move(
        self, x: int, y: int,
    ) -> Tuple[bool, Optional[str]]:
        """Refused: the pointer is the user's, and an app takes no posted move."""
        from backend.core import cursor_free

        return await self._cursor_free(f"mouse_move ({x}, {y})", cursor_free.hover_refusal())

    async def _cu_drag(
        self, sx: int, sy: int, ex: int, ey: int,
    ) -> Tuple[bool, Optional[str]]:
        """Click-drag from start to end, without the user's cursor."""
        from backend.core import cursor_free

        done = await cursor_free.drag((sx, sy), (ex, ey), **self._as_seen())
        return await self._cursor_free(f"drag ({sx},{sy})->({ex},{ey})", done)

    async def _cu_mouse_button(
        self, action: str, x: int, y: int,
    ) -> Tuple[bool, Optional[str]]:
        """One half of a click (button down, or up) at a screen point."""
        from backend.core import cursor_free

        # A press is judged against the picture; a release never is (the
        # button is always let up).
        down = action == "left_mouse_down"
        done = await cursor_free.click((x, y), phase="down" if down else "up", **(self._as_seen() if down else {}))
        return await self._cursor_free(f"{action} ({x}, {y})", done)

    @staticmethod
    def _map_cu_key(key: str) -> str:
        """Map Claude Computer Use key names to pyautogui key names."""
        # The platform's "super" key: Command on macOS, the Windows key elsewhere.
        sup = "command" if sys.platform == "darwin" else "win"
        m = {
            "return": "return", "enter": "return",
            "super": sup, "meta": sup, "cmd": sup, "win": sup, "windows": sup,
            "command": sup,
            "ctrl": "ctrl", "control": "ctrl",
            "alt": "alt", "option": "alt",
            "shift": "shift", "space": "space", "tab": "tab",
            "escape": "escape", "esc": "escape",
            "backspace": "backspace", "delete": "delete",
            "up": "up", "down": "down", "left": "left", "right": "right",
            "page_up": "pageup", "page_down": "pagedown",
            "home": "home", "end": "end",
        }
        return m.get(key.lower(), key.lower())

    # ------------------------------------------------------------------
    # Computer Use — conversation management
    # ------------------------------------------------------------------

    @staticmethod
    def _prune_cu_screenshots(messages: list) -> None:
        """Replace old base64 screenshots with placeholders to manage tokens.

        Keeps only the most recent ``_CU_PRUNE_AFTER`` images.
        """
        images: list = []
        for msg in messages:
            if msg.get("role") != "user":
                continue
            content = msg.get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                inner = item.get("content")
                if not isinstance(inner, list):
                    continue
                for sub in inner:
                    if isinstance(sub, dict) and sub.get("type") == "image":
                        images.append(sub)

        excess = len(images) - _CU_PRUNE_AFTER
        if excess > 0:
            for img_ref in images[:excess]:
                img_ref.clear()
                img_ref["type"] = "text"
                img_ref["text"] = "[earlier screenshot omitted]"

    # ------------------------------------------------------------------
    # Legacy: Step 1: CAPTURE
    # ------------------------------------------------------------------

    async def _capture_screen(
        self,
    ) -> Tuple[Optional[str], int, int]:
        """Capture screenshot — tries FramePipeline first, falls back to screencapture.

        Returns (base64_jpeg, width, height) or (None, 0, 0) on failure.
        Image is downscaled to logical screen resolution so Claude coords
        map directly to the actuator's coordinate space.
        """
        # --- Primary: FramePipeline.latest_frame (sub-10ms if running) ---
        frame_data = self._try_frame_pipeline()
        if frame_data is not None:
            return self._process_frame(frame_data)

        # --- Fallback: screencapture subprocess ---
        return await self._capture_via_subprocess()

    def _try_frame_pipeline(self):
        """Try to get latest frame from the existing FramePipeline/VisionCortex."""
        for import_path in (
            "backend.vision.realtime.frame_pipeline",
            "vision.realtime.frame_pipeline",
        ):
            try:
                import importlib
                mod = importlib.import_module(import_path)
                # Try VisionCortex singleton
                try:
                    cortex_mod = importlib.import_module(import_path.replace("frame_pipeline", "vision_cortex"))
                    cortex_cls = getattr(cortex_mod, "VisionCortex", None)
                    if cortex_cls and hasattr(cortex_cls, "get_instance"):
                        cortex = cortex_cls.get_instance()
                        if cortex and hasattr(cortex, "_pipeline") and cortex._pipeline:
                            frame = cortex._pipeline.latest_frame
                            if frame is not None:
                                logger.info("[LeanVision] Frame from VisionCortex (sub-10ms)")
                                return frame
                except Exception:
                    pass

                break  # Import succeeded but no frame available
            except ImportError:
                continue
        return None

    def _process_frame(self, frame_data) -> Tuple[Optional[str], int, int]:
        """Convert a FrameData (numpy RGB array) to base64 JPEG."""
        try:
            from PIL import Image
            img = Image.fromarray(frame_data.data)
            if img.mode == "RGBA":
                img = img.convert("RGB")
            return self._downscale_and_encode(img)
        except Exception as exc:
            logger.warning("[LeanVision] FramePipeline frame processing failed: %s", exc)
            return None, 0, 0

    async def _capture_via_subprocess(self) -> Tuple[Optional[str], int, int]:
        """Fallback: capture via screencapture subprocess."""
        os.makedirs(_TMP_DIR, exist_ok=True)
        tmp_path = os.path.join(_TMP_DIR, f"lean_{uuid.uuid4().hex[:8]}.png")

        try:
            proc = await asyncio.create_subprocess_exec(
                capture_gate.screencapture(), "-x", "-m", "-C", tmp_path,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            returncode = await asyncio.wait_for(
                proc.wait(), timeout=_CAPTURE_TIMEOUT_S,
            )
            if returncode != 0:
                logger.error("[LeanVision] screencapture exit code %d", returncode)
                return None, 0, 0

            from PIL import Image
            img = Image.open(tmp_path)
            if img.mode == "RGBA":
                img = img.convert("RGB")
            return self._downscale_and_encode(img)

        except asyncio.TimeoutError:
            logger.error("[LeanVision] screencapture timed out (%.1fs)", _CAPTURE_TIMEOUT_S)
            return None, 0, 0
        except Exception as exc:
            logger.error("[LeanVision] capture error: %s", exc)
            return None, 0, 0
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _downscale_and_encode(self, img) -> Tuple[Optional[str], int, int]:
        """Downscale PIL image to logical screen coords and encode as base64 JPEG."""
        from PIL import Image as _Image
        capture_w, capture_h = img.size

        # Downscale to logical screen resolution so Claude coords = actuator coords
        logical_w, logical_h = self._get_logical_screen_size()
        if logical_w > 0 and logical_h > 0 and (capture_w, capture_h) != (logical_w, logical_h):
            img = img.resize((logical_w, logical_h), _Image.Resampling.LANCZOS)

        # If still over max dimension, downscale further
        cur_w, cur_h = img.size
        if max(cur_w, cur_h) > _MAX_IMAGE_DIM:
            ratio = _MAX_IMAGE_DIM / max(cur_w, cur_h)
            img = img.resize((int(cur_w * ratio), int(cur_h * ratio)), _Image.Resampling.LANCZOS)
            self._last_coord_scale = 1.0 / ratio
        else:
            self._last_coord_scale = 1.0

        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=_JPEG_QUALITY)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        final_w, final_h = img.size
        return b64, final_w, final_h

    def _get_logical_screen_size(self) -> Tuple[int, int]:
        """Get the logical (non-Retina) screen dimensions.

        Cached after first call.  Falls back to (0, 0) if unavailable.
        """
        if self._screen_size is not None:
            return self._screen_size
        try:
            if sys.platform == "darwin":
                # Points, as pointer actions are posted in (a Retina capture
                # is twice that in pixels: scaling by it clicked twice as far).
                import Quartz
                bounds = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
                w, h = int(bounds.size.width), int(bounds.size.height)
            else:
                import pyautogui
                w, h = pyautogui.size()
            self._screen_size = (w, h)
            logger.info("[LeanVision] Logical screen size: %dx%d", w, h)
            return (w, h)
        except Exception as exc:
            logger.warning("[LeanVision] Could not get screen size: %s", exc)
            self._screen_size = (0, 0)
            return (0, 0)

    # ------------------------------------------------------------------
    # Step 2: THINK
    # ------------------------------------------------------------------


    @staticmethod
    def _parse_response(raw: str) -> Dict[str, Any]:
        """Extract JSON from vision model response, repairing common errors."""
        from backend.core.llm_json import parse_json_object

        result = parse_json_object(raw)
        if result is not None:
            return result
        logger.warning("[LeanVision] Could not parse response: %s", raw[:300])
        return {"goal_achieved": False, "reasoning": f"Unparseable response: {raw[:100]}"}

    # ------------------------------------------------------------------
    # Stagnation detection
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Multi-step goal detection
    # ------------------------------------------------------------------

    @staticmethod
    def _goal_requires_interaction(goal: str) -> bool:
        """Detect if a goal involves interaction beyond just opening an app.

        Used to prevent premature goal_achieved on turn 1 when the model
        sees the app already open but hasn't performed the actual task.
        """
        goal_lower = goal.lower()
        interaction_signals = (
            "message", "send", "type", "write", "reply", "text",
            "search", "click", "navigate", "play", "post",
            "saying", "tell", "ask",
        )
        return any(signal in goal_lower for signal in interaction_signals)
