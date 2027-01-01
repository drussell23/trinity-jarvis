"""Batch 0b-1: the stray vision path, screen observation and the HUD go out
through the one paid-call seam, with their models named by the policy.

Nothing here reaches a provider: Anthropic's client and the lane's brains
are stand-ins; the ledger is in ``tmp_path``.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import io
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import paid_lanes
from tests.support import fake_credentials as fake
from tests.support.painted_stand_in import recorded

REPO = Path(__file__).resolve().parents[2]
M = 1_000_000


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "JARVIS_CLAUDE_DAILY_CAP_USD"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    yield path
    asyncio.run(sl.close_ledger())


def rows(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    found = db.execute("SELECT model, job, state, reserved_usd, actual_usd FROM holds").fetchall()
    db.close()
    return found


def png(width: int, height: int) -> str:
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (10, 20, 30)).save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


# ------------------------------------------------------------------ models from the policy
def test_a_job_has_its_model_from_the_policy_and_dear_models_are_opt_in(tmp_path, monkeypatch):
    assert lane.job_model("screen_observation") == ("claude", "claude-haiku-5-5")
    with pytest.raises(lane.BrainFault) as missing:
        lane.job_model("no_such_job")
    assert missing.value.kind == "not_configured"

    from backend.core import policy_file
    policy = tmp_path / "policy.yaml"
    policy.write_text("assistant_models:\n  gated_models: [claude-opus-5-5]\n  jobs:\n"
                      "    routine: {provider: claude, model: claude-opus-5-5}\n"
                      "    escalation: {provider: claude, model: claude-opus-5-5, opt_in: true}\n", encoding="utf-8")
    monkeypatch.setattr(policy_file, "location", lambda: policy)
    with pytest.raises(lane.BrainFault) as gated:
        lane.job_model("routine")
    assert gated.value.kind == "gated" and gated.value.kind in lane.STANDING_FAULTS
    assert lane.job_model("escalation") == ("claude", "claude-opus-5-5")


def test_every_model_the_policy_names_for_a_job_is_priced():
    import yaml

    from backend.core import paid_prices
    policy = yaml.safe_load((REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text())
    for job, entry in policy["assistant_models"]["jobs"].items():
        assert paid_prices.price_of(entry["provider"], entry["model"]) is not None, job


# ------------------------------------------------------------------ the Claude transport
class Messages:
    def __init__(self, response=None, error=None):
        self.sent, self.response, self.error = [], response, error

    async def create(self, **body):
        self.sent.append(body)
        if self.error is not None:
            raise self.error
        return self.response


def stand_in(monkeypatch, messages):
    monkeypatch.setattr(lane, "claude_client", lambda: SimpleNamespace(messages=messages))


def test_a_claude_answer_goes_through_the_seam_and_is_settled_to_its_usage(ledger, monkeypatch):
    from backend.core import secret_vault
    messages = Messages(SimpleNamespace(
        content=[SimpleNamespace(type="text", text="A spreadsheet is open.")],
        usage={"input_tokens": 900, "output_tokens": 30, "cache_read_input_tokens": 0}))
    stand_in(monkeypatch, messages)
    image = recorded(png(1440, 900))                          # painted first: the gate asks

    async def go():
        from backend.core import frame_gate
        with secret_vault.turn_scope():
            # Cleared at the screen gate as a real sender does: the seam sends no other picture (image_egress).
            return await lane.claude_message("screen_observation", max_tokens=256, messages=frame_gate.require_payload_egress(
                "screen_observation", [{"role": "user", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": image}},
                    {"type": "text", "text": "my verification code is 4 3 9 1 8 2; describe the screen"}]}]))
    text = asyncio.run(go())
    assert text == "A spreadsheet is open."
    [body] = messages.sent
    assert body["model"] == "claude-haiku-5-5" and body["max_tokens"] == 256
    words = body["messages"][0]["content"][1]["text"]
    assert "4 3 9 1 8 2" not in words and "[[secret:spoken_code:" in words
    assert body["messages"][0]["content"][0]["source"]["data"] == image                 # the image itself untouched
    [(model, job, state, reserved, actual)] = rows(ledger)
    assert (model, job, state) == ("claude-haiku-5-5", "screen_observation", "settled")
    assert actual == pytest.approx((900 * 0.10 + 30 * 0.50) / M)
    # Held by the image's pixels (1440 x 900 / 750 = 1728 tokens), not its base64 bytes.
    ceiling = lane.prompt_ceiling_tokens({"messages": body["messages"]}, images_by_pixels=True)
    assert 1728 < ceiling < 1728 + 400
    assert reserved == pytest.approx((ceiling * 0.10 + 256 * 0.50) / M)


def test_an_image_is_held_by_its_pixels_only_where_it_is_billed_that_way():
    image = png(1000, 750)
    part = [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                                         "data": image}}]}]
    by_pixels = lane.prompt_ceiling_tokens(part, images_by_pixels=True)
    by_bytes = lane.prompt_ceiling_tokens(part)
    assert 1000 <= by_pixels <= 1000 + 200 and by_bytes > len(image)


def test_a_claude_refusal_is_released_and_said_honestly(ledger, monkeypatch):
    class TooMany(Exception):
        status_code = 429
    stand_in(monkeypatch, Messages(error=TooMany("rate limited")))
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(lane.claude_message("screen_observation", max_tokens=64,
                                        messages=[{"role": "user", "content": "hi"}]))
    assert fault.value.kind == "rate_limited"
    assert [(s, a) for _m, _j, s, _r, a in rows(ledger)] == [("released", 0.0)]


def test_claude_switched_off_sends_nothing(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_ENABLED", "false")
    messages = Messages()
    stand_in(monkeypatch, messages)
    with pytest.raises(lane.BrainFault) as fault:
        asyncio.run(lane.claude_message("screen_observation", max_tokens=64,
                                        messages=[{"role": "user", "content": "hi"}]))
    assert fault.value.kind == "lane_off" and messages.sent == [] and rows(ledger) == []


# ------------------------------------------------------------------ the three paths
def _source(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def _function(rel: str, name: str) -> ast.AST:
    tree = ast.parse(_source(rel))
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_screen_observation_asks_claude_through_the_seam_only():
    fn = _function("backend/api/unified_command_processor.py", "_handle_screen_observation")
    calls = {ast.unparse(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)}
    assert "voice_brain_lane.claude_message" in calls
    assert not {c for c in calls if c.endswith("Anthropic") or c.endswith("messages.create")}
    imported = {a.name for n in ast.walk(fn) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert "anthropic" not in imported and not any(
        isinstance(n, ast.ImportFrom) and (n.module or "").startswith("anthropic") for n in ast.walk(fn))
    assert not [n for n in ast.walk(fn) if isinstance(n, ast.Constant) and str(n.value).startswith("claude-")]


def test_the_vision_reflex_asks_the_deep_brain_and_holds_no_key_of_its_own(monkeypatch):
    source = _source("backend/vision/vision_reflex.py")
    assert "DOUBLEWORD_API_KEY" not in source and "aiohttp" not in source and "api.doubleword.ai" not in source
    from backend.vision import vision_reflex

    asked = []

    async def deep(role, messages, *, caller_id, max_tokens, temperature=None, tools=None):
        asked.append((role, caller_id, max_tokens, temperature))
        return "def reflex_extract(b64_png: str) -> dict:\n    return {}\n", None

    async def read(self, _b64):
        return "a green ball"
    monkeypatch.setattr(lane, "call", deep)
    monkeypatch.setattr(vision_reflex.VisionReflexCompiler, "_read_frame", read)
    compiler = vision_reflex.VisionReflexCompiler.__new__(vision_reflex.VisionReflexCompiler)
    _fn, code = asyncio.run(compiler._tier4_architect_synthesis("t", "b64", {}, lambda _m: None))
    assert asked == [(lane.DEEP, "vision-reflex", vision_reflex._ARCHITECT_MAX_TOKENS, 0.1)]
    assert code.startswith("def reflex_extract")


def test_the_vision_reflex_refused_by_the_lane_gives_up_quietly(monkeypatch):
    from backend.vision import vision_reflex

    async def refused(*_a, **_k):
        raise lane.BrainFault("spend_cap", "over")

    async def read(self, _b64):
        return "a green ball"
    monkeypatch.setattr(lane, "call", refused)
    monkeypatch.setattr(vision_reflex.VisionReflexCompiler, "_read_frame", read)
    compiler = vision_reflex.VisionReflexCompiler.__new__(vision_reflex.VisionReflexCompiler)
    said = []
    assert asyncio.run(compiler._tier4_architect_synthesis("t", "b64", {}, said.append)) == (None, None)
    assert said[-1] == "The deep brain could not write the reflex: spend_cap"


def test_the_hud_asks_the_lanes_brains_realtime_never_a_model_or_the_batch_queue(monkeypatch):
    asked = []

    async def complete(role, messages, *, caller_id, max_tokens=None):
        asked.append((role, caller_id, max_tokens, messages))
        return '{"category": "query"}'
    monkeypatch.setattr(lane, "complete", complete)
    brain = lane.LaneBrain()
    assert asyncio.run(brain.prompt_only("what time is it", caller_id="voice_query", max_tokens=50, role=lane.FAST)) \
        == '{"category": "query"}'
    asyncio.run(brain.prompt_only("plan this", caller_id="tooluse_iter1", max_tokens=900, role=lane.DEEP))
    assert asked == [(lane.FAST, "voice_query", 50, [{"role": "user", "content": "what time is it"}]),
                     (lane.DEEP, "tooluse_iter1", 900, [{"role": "user", "content": "plan this"}])]
    for rel, role in (("backend/hud/voice_command_router.py", "FAST"), ("backend/hud/query_executor.py", "FAST"),
                      ("backend/hud/tool_use_orchestrator.py", "DEEP")):
        source = _source(rel)
        tree = ast.parse(source)
        prompts = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func).endswith("prompt_only")]
        assert prompts and all({k.arg for k in n.keywords} >= {"role", "caller_id", "max_tokens"} for n in prompts), rel
        assert all("model" not in {k.arg for k in n.keywords} and "sla" not in {k.arg for k in n.keywords}
                   for n in prompts), rel
        assert all(ast.unparse(next(k.value for k in n.keywords if k.arg == "role")) == role for n in prompts), rel
        assert "Qwen/" not in source, rel


def test_the_hud_router_is_given_the_lane_not_a_doubleword_client_of_its_own():
    source = _source("backend/main.py")
    start = source.index("from backend.hud.voice_command_router import VoiceCommandRouter")
    block = source[start:start + 1500]
    assert "LaneBrain()" in block and "DoublewordProvider" not in block
