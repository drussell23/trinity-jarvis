"""LocalVisionClient against a stand-in OpenAI-compatible server, and the
multi-space handler's decision to look at a space."""
from __future__ import annotations

import asyncio
import io
import os
import sys
import threading
from types import SimpleNamespace

import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

#: These test J-Prime's path: the brain the policy names for looks is pinned to it.
pytestmark = pytest.mark.usefixtures("vision_on_the_mind")

BACKEND = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "backend"))
if BACKEND not in [os.path.abspath(p) for p in sys.path]:
    sys.path.insert(0, BACKEND)

from aiohttp import web  # noqa: E402
from PIL import Image  # noqa: E402

from tests.support.painted_stand_in import recorded  # noqa: E402
from vision.local_vision_client import LocalVisionClient, to_jpeg  # noqa: E402


def _png(size=(2000, 1000)):
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 120, 200)).save(buf, "PNG")
    return recorded(buf.getvalue())                          # painted first: the gate asks


class FakeModelServer:
    def __init__(self):
        self.mode = "ok"
        self.requests = []

    def app(self):
        async def chat(request):
            body = await request.json()
            self.requests.append(body)
            if self.mode == "http_error":
                return web.Response(status=404, text='{"error":"model not found"}')
            msg = {"role": "assistant", "content": "Notepad shows notes.txt."}
            if self.mode == "reasoning_only":
                msg = {"role": "assistant", "content": "", "reasoning": "Let me think..."}
            return web.json_response({"choices": [{"message": msg}]})

        app = web.Application()
        app.router.add_post("/v1/chat/completions", chat)
        return app


@pytest.fixture
def server():
    srv = FakeModelServer()
    loop = asyncio.new_event_loop()
    ready = threading.Event()
    state = {}

    async def start():
        runner = web.AppRunner(srv.app())
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        state["runner"], state["port"] = runner, site._server.sockets[0].getsockname()[1]
        ready.set()

    t = threading.Thread(target=lambda: (loop.run_until_complete(start()), loop.run_forever()), daemon=True)
    t.start()
    assert ready.wait(10)
    yield srv, f"http://127.0.0.1:{state['port']}/v1"
    asyncio.run_coroutine_threadsafe(state["runner"].cleanup(), loop).result(10)
    loop.call_soon_threadsafe(loop.stop)
    t.join(5)


def test_jpeg_is_bounded_for_every_input_kind():
    import numpy as np

    for image in (_png(), Image.open(io.BytesIO(_png())), np.zeros((900, 3000, 3), dtype=np.uint8)):
        jpeg, size = to_jpeg(image, 1280)
        out = Image.open(io.BytesIO(jpeg))
        assert out.format == "JPEG" and max(out.size) == 1280 and size == out.size


def test_encode_says_the_size_the_model_is_shown():
    import numpy as np

    client = LocalVisionClient(base_url="http://x", model="m", max_dim=1000)
    part, size = client.encode(np.zeros((900, 3000, 3), dtype=np.uint8))
    assert size == (1000, 300) and part["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert client.image_part(np.zeros((10, 20, 3), dtype=np.uint8))["type"] == "image_url"


def test_describe_sends_openai_image_payload(server):
    srv, url = server
    client = LocalVisionClient(base_url=url, model="jarvis-vision:8b")
    ans = asyncio.run(client.describe(_png(), "what is here?"))
    assert ans.ok and ans.text == "Notepad shows notes.txt." and ans.model == "jarvis-vision:8b"
    body = srv.requests[0]
    assert body["model"] == "jarvis-vision:8b"
    parts = body["messages"][0]["content"]
    assert parts[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert parts[1] == {"type": "text", "text": "what is here?"}


def test_thinking_model_is_reported_not_blank(server):
    srv, url = server
    srv.mode = "reasoning_only"
    ans = asyncio.run(LocalVisionClient(base_url=url, model="m").describe(_png(), "q"))
    assert not ans.ok and ans.error == "reasoning_only"


def test_failures_never_raise(server):
    srv, url = server
    srv.mode = "http_error"
    assert asyncio.run(LocalVisionClient(base_url=url, model="m").describe(_png(), "q")).error.startswith("http_404")
    dead = LocalVisionClient(base_url="http://127.0.0.1:9/v1", model="m", timeout_s=2)
    assert not asyncio.run(dead.describe(_png(), "q")).ok
    assert asyncio.run(LocalVisionClient(base_url=url, model="m").describe(b"not an image", "q")).error.startswith("bad_image")


def test_disabled_without_a_model_or_by_flag(monkeypatch):
    monkeypatch.delenv("JARVIS_VISION_MODEL_NAME", raising=False)
    assert not LocalVisionClient().enabled
    assert asyncio.run(LocalVisionClient().describe(_png(), "q")).error == "disabled"
    monkeypatch.setenv("JARVIS_VISION_MODEL_NAME", "m")
    monkeypatch.setenv("JARVIS_LOCAL_VISION_ENABLED", "false")
    assert not LocalVisionClient().enabled


# --- handler: when to look ------------------------------------------------------

class _Detector:
    """Windows-agent-shaped detector: one notepad on desktop 2, capture works."""

    def __init__(self):
        self.captured = []

    def is_available(self):
        return True

    def get_windows_for_space(self, space_id):
        return [{"app": "Notepad", "title": "notes.txt"}] if space_id == 2 else []

    async def enumerate_all_spaces_async(self):
        return [{"space_id": 1}, {"space_id": 2}]

    async def capture_space_async(self, space_id, max_dim=None):
        self.captured.append(space_id)
        return SimpleNamespace(ok=True, png=_png((64, 48)), meta={"desktop": space_id}, error=None)


def _handler(monkeypatch, url):
    from context_intelligence.handlers import multi_space_query_handler as m
    import vision.local_vision_client as lvc

    monkeypatch.setattr(lvc, "_client", LocalVisionClient(base_url=url, model="jarvis-vision:8b"))
    h = m.MultiSpaceQueryHandler(yabai_detector=_Detector())

    async def edge(space_id):  # validator stub: both spaces exist, nothing special
        return SimpleNamespace(edge_case=None, success=True, message="", state_info=None)

    monkeypatch.setattr(h.space_manager, "handle_edge_case", edge)
    return h


def test_named_space_question_looks_and_grounds_the_prompt(server, monkeypatch):
    srv, url = server
    h = _handler(monkeypatch, url)
    res = asyncio.run(h.handle_query("what's on desktop 2"))
    assert h.yabai_detector.captured == [2]
    r = res.results[0]
    assert r.vision_analysis["description"] == "Notepad shows notes.txt."
    assert r.content_summary == "Notepad: notes.txt — Notepad shows notes.txt."
    prompt = srv.requests[0]["messages"][0]["content"][1]["text"]
    assert "- Notepad: notes.txt" in prompt and "what's on desktop 2" in prompt


def test_search_across_spaces_does_not_spend_model_calls(server, monkeypatch):
    srv, url = server
    h = _handler(monkeypatch, url)
    res = asyncio.run(h.handle_query("which space has notepad"))
    assert h.yabai_detector.captured == [] and srv.requests == []
    assert "Space 2" in res.synthesis


def test_model_failure_keeps_the_window_summary(server, monkeypatch):
    srv, url = server
    srv.mode = "reasoning_only"
    h = _handler(monkeypatch, url)
    r = asyncio.run(h.handle_query("what's on desktop 2")).results[0]
    assert r.content_summary == "Notepad: notes.txt"
    assert r.vision_analysis == {"error": "reasoning_only", "source": "vision_model", "model": "jarvis-vision:8b"}


def test_vision_is_served_by_the_mind_by_default(monkeypatch):
    # Vision follows J-Prime -- the endpoint the generation lane resolves --
    # not a hardcoded Ollama address; an explicit URL is still an override.
    monkeypatch.delenv("JARVIS_LOCAL_VISION_URL", raising=False)
    monkeypatch.delenv("JARVIS_PRIME_URL", raising=False)
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_BASE_URL", "http://127.0.0.1:8000")
    assert LocalVisionClient(model="m").base_url == "http://127.0.0.1:8000/v1"
    monkeypatch.setenv("JARVIS_LOCAL_VISION_URL", "http://elsewhere:9/v1")
    assert LocalVisionClient(model="m").base_url == "http://elsewhere:9/v1"


@pytest.mark.parametrize("is_painted, is_cleared", [(True, True), (True, False), (False, True), (False, False)])
def test_the_jpeg_is_painted_and_cleared_only_if_its_picture_was(is_painted, is_cleared):
    import base64

    import numpy as np

    from backend.core import painted_pictures, secret_vault
    from backend.vision.local_vision_client import LocalVisionClient
    shade = 10 + 2 * is_painted + is_cleared                       # (its own picture: marks go by content)
    image = np.full((40, 80, 3), shade, np.uint8)
    client = LocalVisionClient.__new__(LocalVisionClient)
    client.max_dim = 80
    with secret_vault.turn_scope():
        if is_painted:
            painted_pictures.record(image)
        if is_cleared:
            secret_vault.clear_frame(image)
        part, size = client.encode(image)
        head, _, data = part["image_url"]["url"].partition(",")
        jpeg = base64.b64decode(data)
        assert painted_pictures.all_painted([jpeg]) is is_painted
        assert secret_vault.frame_is_cleared(jpeg) is is_cleared
    assert part["type"] == "image_url" and head == "data:image/jpeg;base64" and size == (80, 40)
