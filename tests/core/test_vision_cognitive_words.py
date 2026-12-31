"""The older look before a planned task: what it hands a planning model names apps, and quotes nothing.
So does the older screen analyser's prompt."""
import asyncio
import logging
from types import SimpleNamespace

from backend.core.agentic_task_runner import AgenticTaskRunner
from backend.core.vision_cognitive_loop import VisionCognitiveLoop, VisualState


def _state():
    return VisualState(space_id=2, current_app="Harbour", applications=["Harbour"],
                       visible_windows=[{"app": "Harbour", "title": "made-up account 1234"}],
                       screen_text=["made-up words on the screen"])


def test_the_state_for_a_prompt_names_the_apps_and_quotes_no_title_or_text():
    said = _state().to_context_string()
    assert "Harbour" in said and "Visible Windows" in said
    assert "1234" not in said and "made-up" not in said


def test_the_runners_look_hands_on_no_title_and_no_text():
    async def look(**_kwargs):
        return _state(), SimpleNamespace(current_space_id=2, total_spaces=3, app_locations={"Harbour": [2]})
    loop = SimpleNamespace(look=look, get_visual_context_for_prompt=lambda: _state().to_context_string())
    runner = SimpleNamespace(_vision_cognitive_loop=loop, logger=logging.getLogger("t"), tts_callback=None,
                             config=SimpleNamespace(vision_pre_analysis=True, vision_include_ocr=False),
                             _last_visual_state=None, _last_space_context=None)
    found = asyncio.run(AgenticTaskRunner._phase_vision(runner, "a goal", {}, False))
    assert found["current_app"] == "Harbour" and found["visible_windows"] == [{"app": "Harbour"}]
    assert "made-up" not in repr(found)


def test_the_older_analysers_prompt_names_a_window_by_its_app_and_place():
    from backend.api.pure_vision_intelligence import PureVisionIntelligence
    window = SimpleNamespace(app_name="Harbour", window_title="made-up account 1234", space_id=2, is_fullscreen=True)
    said = PureVisionIntelligence._build_window_details(None, {"windows": [window]}, SimpleNamespace())
    assert said == "- Harbour (Desktop 2) [fullscreen]"
