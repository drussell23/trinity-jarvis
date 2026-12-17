"""JARVIS looks through the Mind.

2026-11-11, 13:14, "check my gpu": JARVIS answered "I don't have a vision
model configured" beside a Mind that could see. Three things were true at
once:

* the Body's vision client was "disabled" because no model was NAMED in the
  Body -- though which model sees is the Mind's knowledge;
* the app-control agent did not use that client: it dialled a second "vision
  server on port 8001" that nothing serves, tried to start a GCP VM, called a
  paid API directly (no credit), and then reported the step as DONE -- so the
  task was a success and JARVIS said "Terminal has fetched your GPU details";
* a position a vision model gives is on that model's grid (0-1000 for the
  Mind's model), and a click takes display points.
"""
from __future__ import annotations

import asyncio
import base64
import io
from typing import Any, Dict, List

import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

#: These test J-Prime's path: the brain the policy names for looks is pinned to it.
pytestmark = pytest.mark.usefixtures("vision_on_the_mind")
from aiohttp import web
from PIL import Image

from backend.vision import local_vision_client as lvc

NAMES = ("JARVIS_VISION_MODEL_NAME", "JARVIS_LOCAL_VISION_URL", "JARVIS_LOCAL_VISION_ENABLED", lvc.GRID_ENV,
         "JARVIS_PRIME_URL", "JARVIS_PRIME_API_URL", "JARVIS_INVINCIBLE_NODE_IP", "JARVIS_PRIME_HOST",
         "JARVIS_PRIME_PORT", "JARVIS_LOCAL_MODEL_BASE_URL")


def _jpeg(size=(1536, 960)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 120, 200)).save(buf, "JPEG")
    return buf.getvalue()


class Mind:
    """Stands in for J-Prime's chat endpoint."""

    def __init__(self) -> None:
        self.requests: List[Dict[str, Any]] = []
        self.status = 200
        self.text = "Terminal shows Apple M1."
        self.routing: Dict[str, Any] = {"mode": "upstream", "lane": "doubleword", "vision": True,
                                        "coordinate_grid": 1000}
        self.served = "org/sees-things"

    async def chat(self, request: web.Request) -> web.Response:
        self.requests.append(await request.json())
        if self.status != 200:
            return web.json_response({"detail": {"error": "doubleword: the call carries an image and no vision "
                                                          "model is configured (set DOUBLEWORD_VISION_MODEL)"}},
                                     status=self.status)
        return web.json_response({"model": self.served, "x_jarvis_routing": self.routing,
                                  "choices": [{"message": {"role": "assistant", "content": self.text}}]})


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(lvc, "_client", None)


@pytest.fixture
async def mind(monkeypatch):
    fake = Mind()
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_post("/v1/chat/completions", fake.chat)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    monkeypatch.setenv("JARVIS_PRIME_URL", f"http://127.0.0.1:{port}")
    yield fake
    await runner.cleanup()


# -- who is asked ----------------------------------------------------------------------------

def test_with_no_mind_declared_and_no_model_named_there_is_no_one_to_ask():
    client = lvc.LocalVisionClient()
    assert client.enabled is False
    assert "no Mind is declared" in client.why_disabled() and "JARVIS_VISION_MODEL_NAME" in client.why_disabled()


async def test_a_declared_mind_is_asked_as_the_mind_and_picks_its_model(mind):
    client = lvc.LocalVisionClient()
    assert client.enabled is True and client.why_disabled() == ""
    answer = await client.describe(_jpeg(), "What is on the screen?", priority="foreground")
    (body,) = mind.requests
    assert body["model"] == lvc.MIND                               # the Mind, not a model name
    assert [part["type"] for part in body["messages"][0]["content"]] == ["image_url", "text"]
    assert answer.ok and answer.text == "Terminal shows Apple M1."
    assert answer.model == "org/sees-things"                       # the model that answered
    assert answer.grid == 1000


async def test_a_model_named_in_the_body_is_asked_by_name(mind, monkeypatch):
    monkeypatch.setenv("JARVIS_VISION_MODEL_NAME", "qwen-local:7b")
    answer = await lvc.LocalVisionClient().describe(_jpeg(), "?")
    assert mind.requests[0]["model"] == "qwen-local:7b" and answer.ok


def test_the_operator_can_switch_it_off_and_it_says_so(monkeypatch):
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:8000")
    monkeypatch.setenv("JARVIS_LOCAL_VISION_ENABLED", "false")
    client = lvc.LocalVisionClient()
    assert client.enabled is False and client.why_disabled() == "disabled by JARVIS_LOCAL_VISION_ENABLED"


def test_where_the_mind_is_is_read_when_asked(monkeypatch):
    """The supervisor moves the Mind while it runs (a cloud node coming up)."""
    client = lvc.LocalVisionClient()
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://127.0.0.1:8000")
    assert client.base_url == "http://127.0.0.1:8000/v1"
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://34.1.2.3:8001")
    assert client.base_url == "http://34.1.2.3:8001/v1"
    monkeypatch.setenv("JARVIS_LOCAL_VISION_URL", "http://10.0.0.9:9000/v1/")
    assert client.base_url == "http://10.0.0.9:9000/v1"


async def test_a_mind_that_cannot_see_is_a_stated_failure_not_an_answer(mind):
    mind.status = 503
    answer = await lvc.LocalVisionClient().describe(_jpeg(), "?")
    assert answer.ok is False and answer.error.startswith("http_503")
    assert "DOUBLEWORD_VISION_MODEL" in answer.error                # what to set reaches the caller

    from backend.vision.screen_question import _explain
    assert _explain(answer.error) == "the Mind has no vision model configured"
    assert _explain("http_503: {}") == "nothing that can see is answering right now"


# -- the grid a position is on ------------------------------------------------------------------

async def test_the_grid_is_the_answering_models_and_a_named_model_may_declare_one(mind, monkeypatch):
    mind.routing = {"mode": "upstream", "lane": "gcp"}              # a server that does not say
    assert (await lvc.LocalVisionClient().describe(_jpeg(), "?")).grid is None
    monkeypatch.setenv(lvc.GRID_ENV, "1000")
    assert (await lvc.LocalVisionClient().describe(_jpeg(), "?")).grid == 1000
    mind.routing = {"coordinate_grid": None}                        # the server says: pixels
    assert (await lvc.LocalVisionClient().describe(_jpeg(), "?")).grid is None


@pytest.mark.parametrize("x, y, grid, sent, target, expected", [
    (855, 830, 1000, (1440, 900), (1440, 900), (1231, 747)),        # 2026-11-11 probe: true centre (1230, 750)
    (278, 831, 1000, (1280, 800), (1440, 900), (400, 748)),         # whatever size was sent
    (640, 400, None, (1280, 800), (1440, 900), (720, 450)),         # pixels of the image sent
    (768, 480, None, (1536, 960), (3072, 1920), (1536, 960)),       # a Retina frame
    (1000, 1000, 1000, (10, 10), (1440, 900), (1439, 899)),         # past the edge means the edge
    (-5, 2000, 1000, (10, 10), (1440, 900), (0, 899)),
])
def test_a_position_becomes_a_point_of_the_frame_that_is_clicked(x, y, grid, sent, target, expected):
    assert lvc.to_pixels(x, y, grid=grid, sent=sent, target=target) == expected


# -- every caller sees through the one client ------------------------------------------------------

async def test_the_shared_vision_request_asks_the_mind_and_says_which_grid(mind):
    from backend.core.prime_client import PrimeClient

    stub = object()                                                  # neither method keeps state of its own
    assert await PrimeClient.get_vision_health(PrimeClient.__new__(PrimeClient)) is True
    shot = base64.b64encode(_jpeg()).decode()
    response = await PrimeClient.send_vision_request(stub, shot, "Where is the Run button?")
    assert response.content == "Terminal shows Apple M1." and response.source == "mind_vision"
    # The grid positions are on; the role the Mind answered as and the tokens
    # the look billed (what the Ghost Workspace's watch costs itself with).
    assert response.model == "org/sees-things" and response.metadata["coordinate_grid"] == 1000
    assert set(response.metadata) == {"coordinate_grid", "vision_role", "usage"}
    assert mind.requests[0]["messages"][0]["content"][0]["type"] == "image_url"

    await PrimeClient.send_vision_request(stub, "", "Plan the steps.")     # no image: the prompt alone
    assert mind.requests[1]["messages"] == [{"role": "user", "content": "Plan the steps."}]


async def test_the_shared_vision_request_raises_the_reason_when_nothing_answers(mind):
    from backend.core.prime_client import PrimeClient

    mind.status = 503
    with pytest.raises(RuntimeError, match="DOUBLEWORD_VISION_MODEL"):
        await PrimeClient.send_vision_request(object(), "AAAA", "?")


async def test_with_no_one_to_ask_the_shared_request_says_so_before_any_request():
    from backend.core.prime_client import PrimeClient

    assert await PrimeClient.get_vision_health(PrimeClient.__new__(PrimeClient)) is False
    with pytest.raises(RuntimeError, match="no Mind is declared"):
        await PrimeClient.send_vision_request(object(), "AAAA", "?")


def test_no_second_vision_server_is_dialled():
    import inspect
    from backend.core.prime_client import PrimeClient

    for method in (PrimeClient.send_vision_request, PrimeClient._check_vision_health):
        source = inspect.getsource(method)
        assert "vision_base_url" not in source and "vision_health_url" not in source


# -- the app-control agent ------------------------------------------------------------------------

@pytest.fixture
def agent():
    from backend.neural_mesh.agents import native_app_control_agent as naca
    return naca, naca.NativeAppControlAgent.__new__(naca.NativeAppControlAgent)


async def test_the_agent_asks_the_mind_and_keeps_the_answers_grid(mind, agent):
    _, a = agent
    mind.text = '{"done": false, "action_type": "click", "detail": {"element": "Run", "x": 855, "y": 830}, "message": "m"}'
    decision = await a._ask_jprime_for_action(base64.b64encode(_jpeg()).decode(), "goal", "Terminal", [])
    assert decision["action_type"] == "click" and decision["coordinate_grid"] == 1000
    assert not decision.get("failed")


async def test_a_step_that_could_not_see_is_a_failed_step_and_spends_nothing_behind_the_switch(
        mind, agent, monkeypatch):
    naca, a = agent
    mind.status = 503
    # Claude switched off: the seam refuses before any client is touched.
    from backend.core import voice_brain_lane
    touched: List[str] = []
    monkeypatch.setenv("JARVIS_CLAUDE_ENABLED", "false")
    monkeypatch.setattr(voice_brain_lane, "claude_client", lambda: touched.append("client"))
    decision = await a._ask_jprime_for_action(base64.b64encode(_jpeg()).decode(), "goal", "Terminal", [])
    assert decision["failed"] is True and decision["done"] is False
    assert decision["message"].startswith("I could not see the screen")
    assert "DOUBLEWORD_VISION_MODEL" in decision["message"] and touched == []


def test_the_agent_starts_no_cloud_machine_to_look_and_asks_the_switch_before_every_paid_call():
    import inspect
    from backend.neural_mesh.agents import native_app_control_agent as naca

    source = inspect.getsource(naca)
    assert "ensure_vision_available" not in source and "get_vision_health" not in source
    # Every paid call goes through the one seam, which asks the switches first
    # (tests/core/test_seam_batch_0b2.py): no client, key or model of its own.
    assert "import anthropic" not in source and "AsyncAnthropic" not in source and "ANTHROPIC_API_KEY" not in source
    assert source.count("voice_brain_lane.claude_message(") == 2


def test_a_blind_decision_ends_the_task_as_a_failure():
    """The loop is one long coroutine over a live screen; what it does with a
    failed decision is pinned in its source."""
    import inspect
    from backend.neural_mesh.agents import native_app_control_agent as naca

    # The loop runs inside the screen lease (core.screen_lease), on the screen
    # chosen for the goal (the user's, or JARVIS's display): its body is
    # _steps (run by _run_steps, which stops it with the command), which
    # _interact_unleased calls with that screen.
    source = inspect.getsource(naca.NativeAppControlAgent._steps)
    failed = source.index('if decision.get("failed"):')
    assert source.index("final_message = msg", failed) < source.index("break", failed) < source.index("if done:")


def test_a_position_from_the_model_is_clicked_in_display_points(agent, monkeypatch):
    _, a = agent
    from backend.core import native_display
    monkeypatch.setattr(native_display, "main_display_size", lambda: (1440, 900))
    shot = base64.b64encode(_jpeg((1536, 960))).decode()
    assert a._in_screen_points({"element": "Run", "x": 855, "y": 830}, 1000, shot) == {"element": "Run", "x": 1231, "y": 747}
    assert a._in_screen_points({"x": 768, "y": 480}, None, shot) == {"x": 720, "y": 450}     # pixels of what was sent
    monkeypatch.setattr(native_display, "main_display_size", lambda: None)                    # no display to ask
    assert a._in_screen_points({"x": 855, "y": 830}, 1000, shot) == {"x": 855, "y": 830}
    assert a._in_screen_points({"x": "left", "y": 1}, 1000, shot) == {"x": "left", "y": 1}    # unconvertible: unchanged
