"""
screen_question - answer a question about what the user's screen is showing right now, by looking at it.

(That first line is how the Mind sees this route. It answered "what is on my
gmail?" by looking at the screen -- the account itself is read by the
workspace agent, whether or not Gmail is open; this route is for what is
displayed.)

"Can you see my screen?" used to reach the text-only Mind, which can see
nothing, so JARVIS answered without looking. When the IntentClassifier says
the ANSWER needs the screen (``needs_screen``), the command processor routes
the question here instead: one capture through the vision loop's own
platform cascade, one question to the vision client -- the Mind, which picks
its vision model, or a model named in the Body -- asked as
FOREGROUND -- a person is waiting, so J-Prime may swap an idle primary model
out to admit the vision model when the card cannot hold both.

Every failure is reported as what it is (no vision model declared, the
screen could not be captured, the model could not be loaded), never as a
guess about the screen.
"""
from __future__ import annotations

import base64
import logging
import os
from typing import Any, Dict

logger = logging.getLogger(__name__)


def _reply(success: bool, text: str, **extra: Any) -> Dict[str, Any]:
    return {"success": success, "response": text, "command_type": "VISION",
            "source": "local_vision", **extra}


def _explain(error: str) -> str:
    """A user-facing reason for a failed vision request."""
    err = error or ""
    if "vision model is configured" in err or "DOUBLEWORD_VISION_MODEL" in err:
        return "the Mind has no vision model configured"
    if err.startswith("http_503"):
        return "nothing that can see is answering right now"
    if "need ~" in err and "MiB" in err:
        return ("my vision model can't load right now because the graphics card's memory "
                "is in use")
    if err.startswith(("ClientConnectorError", "ServerDisconnectedError", "TimeoutError")):
        return "my vision model isn't reachable right now"
    if err == "reasoning_only":
        return "my vision model returned no answer"
    return f"my vision model failed ({err[:160]})"


def _not_captured() -> str:
    """Why there is no picture: a part of JARVIS's sight that is still being
    built (its sources changed: an update), else only that it failed."""
    from backend.core import native_build
    for artifact in (native_build.capture_stream(), native_build.sight_daemon()):
        if native_build.building(artifact):
            return f"I can't see your screen yet: {artifact.title} is still being built. Ask me again once it's done."
    return "I tried to look, but I couldn't capture your screen."


async def _what_it_shows() -> str:
    """Which display and Space the capture is of: the main display (the
    capture cascade's, ``screencapture -m``), as desktop_truth knows it.
    "" when that is not known -- never guessed."""
    from backend.core.desktop_truth import bounded_truth
    truth = await bounded_truth()
    main = truth.main_display() if truth is not None else None
    if main is None:
        return ""
    view = f", Space {main.space_in_view}" if main.space_in_view is not None else ""
    return f" -- it shows their main display \"{main.name}\"{view} only"


async def _desktop_notes() -> str:
    from backend.core.desktop_truth import desktop_notes
    return await desktop_notes()


async def answer_about_screen(question: str) -> Dict[str, Any]:
    """Look at the screen and answer *question* about it. Never raises. Its
    cloud calls are a screen question's (``task_budget`` profile
    ``screen_question``): a look, not a task's worth."""
    from backend.core import task_budget

    with task_budget.task_scope(profile="screen_question"):
        return await _answer_about_screen(question)


async def _answer_about_screen(question: str) -> Dict[str, Any]:
    from backend.core.host_platform import os_display_name
    from backend.vision.lean_loop import LeanVisionLoop
    from backend.vision.local_vision_client import LOOK, get_local_vision_client

    client = get_local_vision_client()
    if not client.enabled:
        return _reply(False, "I have nothing to look with: no Mind is declared and no vision model is named, "
                             "so I can't see your screen.")
    try:
        png_b64 = await LeanVisionLoop.get_instance().capture_screen()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[ScreenQuestion] capture failed: %s", exc)
        png_b64 = None
    if not png_b64:
        return _reply(False, _not_captured())

    prompt = (
        f"This is a screenshot of the user's {os_display_name()} screen, taken just now"
        f"{await _what_it_shows()}. "
        f"Answer their question about it: \"{question}\"\n"
        "Describe only what is actually visible: name the applications, windows and "
        "readable text you can see. Be concise and speak to the user directly. If the "
        "question is about a Space or window that is not in this screenshot, say you can't "
        "see it from here -- never describe it from what is shown. This is ONE look: once you "
        "answer, nothing keeps looking at the screen. Never say you are watching, will keep an "
        "eye on it, or will tell them when something appears or finishes; if that is what they "
        "want, say what is on the screen now and that this one look keeps no watch."
    )
    where = await _desktop_notes()
    if where:
        prompt = f"{prompt}\n\n{where}"
    answer = await client.describe(
        base64.b64decode(png_b64), prompt,
        max_tokens=int(os.getenv("JARVIS_SCREEN_ANSWER_MAX_TOKENS", "300")),
        priority="foreground", role=LOOK,
    )
    if not answer.ok:
        logger.warning("[ScreenQuestion] vision model failed: %s", answer.error)
        return _reply(False, f"I tried to look at your screen, but {_explain(answer.error or '')}.")
    logger.info("[ScreenQuestion] answered in %.0fms via %s", answer.latency_ms, answer.model)
    return _reply(True, answer.text, model=answer.model, latency_ms=answer.latency_ms)


__all__ = ["answer_about_screen"]
