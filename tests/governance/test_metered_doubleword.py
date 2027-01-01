"""Every DoubleWord request the Ouroboros engine makes goes through the one paid seam
(``governance/metered_doubleword.py``, a middleware on the engine's one session).

A real aiohttp client talks to a real aiohttp server on loopback that stands in
for DoubleWord: no test reaches the provider, and what is sent is read off the wire.
"""
from __future__ import annotations

import ast
import asyncio
import json
import sqlite3
from pathlib import Path

import pytest

aiohttp = pytest.importorskip("aiohttp")
from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestServer  # noqa: E402

from backend.core import paid_prices  # noqa: E402
from backend.core import spend_ledger as sl  # noqa: E402
from backend.core import voice_brain_lane as lane  # noqa: E402
from backend.core.ouroboros.governance import metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance import metered_doubleword as md  # noqa: E402
from backend.core.ouroboros.governance import paid_lanes  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
MODEL = "deepseek-ai/DeepSeek-V4.1-Flash"
USAGE = {"prompt_tokens": 1200, "completion_tokens": 300, "prompt_tokens_details": {"cached_tokens": 200}}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    monkeypatch.setenv("DOUBLEWORD_API_KEY", "dw-test-key-not-real")
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_DW_ENABLED", "JARVIS_PROVIDER_DW_DISABLED", "JARVIS_DW_DAILY_CAP_USD", "JARVIS_AEGIS_URL",
                "JARVIS_AEGIS_ENABLED", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()
    yield path
    asyncio.run(sl.close_ledger())
    paid_lanes.reset_for_tests()


def holds(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return [(state, mode, job, reserved, actual, json.loads(detail or "{}"), ref)
                for state, mode, job, reserved, actual, detail, ref in db.execute(
                    "SELECT state, mode, job, reserved_usd, actual_usd, detail, ref FROM holds ORDER BY rowid")]
    finally:
        db.close()


class FakeDoubleWord:
    """Answers like DoubleWord; keeps what it was sent."""

    def __init__(self, *, status=200, stream_usage=True, cut_after=None, hold_back=None):
        self.seen, self.status, self.stream_usage, self.cut_after = [], status, stream_usage, cut_after
        self.hold_back = hold_back           # an event: the rest of the stream waits for it

    def app(self):
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self.chat)
        app.router.add_post("/v1/files", self.ok)
        app.router.add_post("/v1/batches", self.ok)
        app.router.add_get("/v1/models", self.ok)
        return app

    async def ok(self, request):
        self.seen.append((request.method, request.path, await request.read()))
        return web.json_response({"id": "x", "data": []})

    async def chat(self, request):
        body = await request.json()
        self.seen.append(("POST", request.path, body))
        if self.status != 200:
            return web.json_response({"error": {"message": "no"}}, status=self.status)
        if not body.get("stream"):
            return web.json_response({"choices": [{"message": {"content": "hello"}}], "usage": USAGE})
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        words = ["Hel", "lo ", "there"]
        for i, word in enumerate(words):
            if self.cut_after is not None and i >= self.cut_after:
                return response
            chunk = {"choices": [{"delta": {"content": word}}]}
            await response.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if i == 0 and self.hold_back is not None:
                await self.hold_back.wait()
        if self.stream_usage:
            await response.write(f"data: {json.dumps({'choices': [], 'usage': USAGE})}\n\n".encode())
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response


def run(fake, scenario):
    async def go():
        server = TestServer(fake.app())
        await server.start_server()
        try:
            async with md.open_session() as session:
                return await scenario(session, str(server.make_url("/v1")))
        finally:
            await server.close()
            for task in list(md._finishing):
                await task
    return asyncio.run(go())


def chat_body(**over):
    return {"model": MODEL, "max_tokens": 400, "messages": [{"role": "user", "content": "fix the press wait"}], **over}


# ================================================================== a chat completion
def test_a_completion_is_held_then_settled_at_what_the_provider_reported(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        with mc.purpose("triage"):
            async with session.post(f"{base}/chat/completions", json=chat_body(service_tier="priority")) as resp:
                return resp.status, await resp.json()
    status, answer = run(fake, scenario)
    assert status == 200 and answer["choices"][0]["message"]["content"] == "hello"     # the caller reads its body
    [(state, mode, job, reserved, actual, detail, _ref)] = holds(ledger)
    usage = paid_prices.usage_from_openai(USAGE)
    assert (state, mode, job) == ("settled", "realtime", "ouroboros:triage")
    assert actual == pytest.approx(paid_prices.price_of("doubleword", MODEL).cost(usage, "realtime"))
    assert reserved > 0                                  # held before it left (the report, billed, may pass it)


def test_without_the_realtime_tier_it_is_priced_at_the_async_tier(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=chat_body()) as resp:
            await resp.json()
    run(fake, scenario)
    state, mode, *_ = holds(ledger)[0]
    assert (state, mode) == ("settled", "async")
    assert md.mode_of({"service_tier": "priority"}) == "realtime" and md.mode_of({}) == "async"


def test_its_words_leave_as_the_seam_sanitized_them(ledger):
    from tests.support import fake_credentials as fake_keys
    fake = FakeDoubleWord()
    body = chat_body(messages=[{"role": "user", "content": f"the key is {fake_keys.ANTHROPIC_KEY} ok"}])

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=body) as resp:
            await resp.json()
    run(fake, scenario)
    sent = json.dumps(fake.seen[0][2])
    assert fake_keys.ANTHROPIC_KEY not in sent and "ok" in sent


def test_a_stream_is_settled_from_its_last_chunk_when_it_ends(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=chat_body(stream=True, service_tier="priority")) as resp:
            return [line async for line in resp.content]
    lines = run(fake, scenario)
    assert any(b"Hel" in line for line in lines)                                    # the caller reads the stream
    assert fake.seen[0][2]["stream_options"] == {"include_usage": True}             # asked for its usage
    state, mode, _job, _reserved, actual, _detail, _ref = holds(ledger)[0]
    usage = paid_prices.usage_from_openai(USAGE)
    assert state == "settled" and actual == pytest.approx(paid_prices.price_of("doubleword", MODEL).cost(usage, mode))


def test_a_stream_that_ends_without_its_usage_is_settled_at_its_prompt_and_what_it_wrote(ledger):
    fake = FakeDoubleWord(stream_usage=False)

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=chat_body(stream=True)) as resp:
            return [line async for line in resp.content]
    run(fake, scenario)
    state, _mode, _job, reserved, actual, detail, _ref = holds(ledger)[0]
    assert state == "settled" and detail.get("settled_at", "").startswith("cut short")
    assert 0 < actual <= reserved
    assert detail["usage"]["output"] == len("Hello there".encode())                 # what it wrote, counted as it came


def test_a_completion_the_provider_refused_is_released(ledger):
    fake = FakeDoubleWord(status=429)

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=chat_body()) as resp:
            return resp.status
    assert run(fake, scenario) == 429
    assert holds(ledger)[0][0] == "released"


def test_with_the_lane_off_nothing_is_sent(ledger, monkeypatch):
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "false")
    paid_lanes.reset_for_tests()
    fake = FakeDoubleWord()

    async def scenario(session, base):
        with pytest.raises(lane.BrainFault) as refused:
            await session.post(f"{base}/chat/completions", json=chat_body())
        return refused.value.kind
    assert run(fake, scenario) == "lane_off"
    assert fake.seen == [] and holds(ledger) == []


def test_an_unpriced_model_is_refused_before_it_is_sent(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        with pytest.raises(lane.BrainFault) as refused:
            await session.post(f"{base}/chat/completions", json=chat_body(model="Qwen/Qwen3.5-397B-A17B-FP8"))
        return refused.value.kind
    assert run(fake, scenario) == "unpriced" and fake.seen == []


# ================================================================== batches, and what is free
def test_a_batch_request_outside_a_metered_batch_is_refused_inside_one_it_passes(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        for path in ("/files", "/batches"):
            with pytest.raises(lane.BrainFault):
                await session.post(f"{base}{path}", data=b"{}")
        assert fake.seen == []
        with md.batch_scope():
            async with session.post(f"{base}/batches", data=b"{}") as resp:
                return resp.status
    assert run(fake, scenario) == 200 and holds(ledger) == []                  # the batch's hold is its submitter's


def test_reading_costs_nothing(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        async with session.get(f"{base}/models") as resp:
            return resp.status
    assert run(fake, scenario) == 200 and holds(ledger) == []


def test_a_batch_is_held_for_its_window_and_settled_when_its_result_is_read(ledger):
    async def scenario():
        with mc.purpose("generate"):
            async with mc._paid(chat_body(), payload={"messages": chat_body()["messages"]}, max_output_tokens=400,
                                mode="batch", ttl_s=md.batch_ttl_s("1h"), provider="doubleword") as paid:
                paid.handed_over("batch_dw_1")
        assert holds(ledger)[0][0] == "held"
        return await md.settle_batch("batch_dw_1", USAGE)
    assert asyncio.run(scenario()) is True
    state, mode, job, _reserved, actual, _detail, ref = holds(ledger)[0]
    usage = paid_prices.usage_from_openai(USAGE)
    assert (state, mode, job, ref) == ("settled", "batch", "ouroboros:generate", "batch_dw_1")
    assert actual == pytest.approx(paid_prices.price_of("doubleword", MODEL).cost(usage, "batch"))


def test_a_batch_window_is_its_completion_window_and_the_time_to_read_it(monkeypatch):
    monkeypatch.setenv("JARVIS_SPEND_HOLD_TTL_S", "900")
    assert md.batch_ttl_s("1h") == 3600 + 900
    assert md.batch_ttl_s("24h") == 86400 + 900
    assert md.batch_ttl_s("90m") == 5400 + 900
    assert md.batch_ttl_s("") is None and md.batch_ttl_s("soon") is None


# ================================================================== the guard
def _dw_files():
    import subprocess
    out = subprocess.run(["git", "ls-files", "backend/core/ouroboros"], cwd=REPO, capture_output=True, text=True)
    for rel in out.stdout.split():
        if rel.endswith(".py"):
            text = (REPO / rel).read_text(encoding="utf-8", errors="replace")
            if "api.doubleword.ai" in text or "DOUBLEWORD_BASE_URL" in text:
                yield rel, text


def test_no_engine_file_that_talks_to_doubleword_builds_an_unmetered_session():
    """Every aiohttp session built in an engine file that names DoubleWord
    carries the metered middleware; none builds an httpx client."""
    unmetered = []
    for rel, text in _dw_files():
        for node in ast.walk(ast.parse(text)):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            owner = getattr(func.value, "id", "") if isinstance(func, ast.Attribute) else ""
            if name == "ClientSession" and not any(k.arg == "middlewares" for k in node.keywords):
                unmetered.append(f"{rel}:{node.lineno}")
            if owner == "httpx" and name in ("AsyncClient", "Client"):
                unmetered.append(f"{rel}:{node.lineno} (httpx)")
    assert unmetered == [], f"DoubleWord sessions not on the paid seam: {unmetered}"


def test_the_providers_one_session_carries_the_middleware():
    source = (REPO / "backend/core/ouroboros/governance/doubleword_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    [get_session] = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_get_session"]
    calls = [n for n in ast.walk(get_session) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "ClientSession"]
    assert calls and all(any(k.arg == "middlewares" for k in c.keywords) for c in calls)


def test_the_batch_submission_holds_its_batch_on_the_seam():
    source = (REPO / "backend/core/ouroboros/governance/doubleword_provider.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    [submit] = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "submit_batch"]
    text = ast.get_source_segment(source, submit)
    paid, scope = text.index("async with _seam_paid("), text.index("with batch_scope():")
    upload, create, handed = (text.index("await self._upload_file("), text.index("await self._create_batch("),
                              text.index("_seam.handed_over(batch_id)"))
    assert paid < scope < upload < create < handed
    assert 'mode="batch"' in text and 'provider="doubleword"' in text
    [poll] = [n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "poll_and_retrieve"]
    poll_text = ast.get_source_segment(source, poll)
    assert poll_text.index("await self._retrieve_result(") < poll_text.index("await settle_batch(pending.batch_id, usage)")


def test_a_stream_still_arriving_when_handed_back_is_settled_when_it_ends(ledger):
    """The middleware returns before the stream has ended: its end reaches the tap later."""
    fake = FakeDoubleWord()

    async def scenario(session, base):
        fake.hold_back = asyncio.Event()
        async with session.post(f"{base}/chat/completions", json=chat_body(stream=True)) as resp:
            first = await resp.content.readline()
            assert holds(ledger)[0][0] == "held"                                 # still arriving: still held
            fake.hold_back.set()
            rest = [line async for line in resp.content]
            for task in list(md._finishing):
                await task
            assert holds(ledger)[0][0] == "settled"          # when the stream ended, not when it was let go
            assert holds(ledger)[0][5].get("settled_at") is None      # at its report, not as cut short
        return first, rest
    first, rest = run(fake, scenario)
    assert b"Hel" in first and any(b"usage" in line for line in rest)
    assert holds(ledger)[0][0] == "settled"


def test_a_hold_handed_over_stays_named_whatever_fails_after(ledger):
    async def scenario():
        with pytest.raises(RuntimeError):
            async with lane.paid_call("doubleword", MODEL, job="ouroboros:generate", payload={"messages": []},
                                      max_output_tokens=100, mode="batch") as paid:
                paid.handed_over("batch_after_error")
                raise RuntimeError("the reply could not be parsed")
    asyncio.run(scenario())
    state, _mode, _job, _r, _a, _d, ref = holds(ledger)[0]
    assert (state, ref) == ("held", "batch_after_error")                         # the provider has the work


def test_a_request_inside_the_assistants_own_paid_call_is_not_held_twice(ledger):
    """The voice lane holds its DoubleWord calls itself (paid_call, job voice_*)
    and shares this session: the middleware must not hold them again as
    engine work -- that put the voice in the engine's pool, which waits while
    the user is being served (found by the comparison run, 2026-11-24)."""
    fake = FakeDoubleWord()

    async def scenario(session, base):
        async with lane.paid_call("doubleword", MODEL, job="voice_fast", payload={"messages": []},
                                  max_output_tokens=100) as call:
            async with session.post(f"{base}/chat/completions", json=chat_body()) as resp:
                await resp.json()
            call.sent()
        # After it, outside any paid call: the engine's own request -- which waits,
        # since the user was just served (the engine's pool yields to live use).
        with pytest.raises(lane.BrainFault) as waits:
            await session.post(f"{base}/chat/completions", json=chat_body())
        return waits.value
    waited = run(fake, scenario)
    assert waited.kind == "yield_to_live" and "ouroboros_autonomous pool waits" in waited.detail
    assert [job for _state, _mode, job, *_ in holds(ledger)] == ["voice_fast"]       # held once, as the voice's


def test_a_stream_the_middleware_holds_does_not_answer_for_the_callers_next_request(ledger):
    fake = FakeDoubleWord()

    async def scenario(session, base):
        async with session.post(f"{base}/chat/completions", json=chat_body(stream=True)) as resp:
            async with session.post(f"{base}/chat/completions", json=chat_body()) as second:
                await second.json()
            [line async for line in resp.content]
    run(fake, scenario)
    assert len(holds(ledger)) == 2                                      # each request its own hold


# ================================================================== pictures (image_egress, gap G2)
OPERATORS_FILE = "/Users/someone/Pictures/plan.png"         # not under any of JARVIS's own folders


def _picture(seed: int) -> str:
    import base64
    import io as _io

    from PIL import Image
    out = _io.BytesIO()
    Image.new("RGB", (4, 3), (seed, 1, 2)).save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def _with_picture(data: str) -> dict:
    return chat_body(messages=[{"role": "user", "content": [
        {"type": "text", "text": "what is wrong in this screenshot?"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64," + data}}]}])


@pytest.fixture
def approvals():
    from backend.core import image_egress
    image_egress.reset_for_tests()
    yield image_egress
    image_egress.reset_for_tests()


def test_a_completion_carrying_a_picture_nobody_cleared_never_leaves(ledger, approvals):
    fake = FakeDoubleWord()
    cleared, uncleared = _picture(1), _picture(2)
    approvals.seal_operator("ov_attachments", OPERATORS_FILE, __import__("base64").b64decode(cleared))

    async def scenario(session, base):
        with mc.purpose("generate"):
            with pytest.raises(lane.BrainFault) as refused:
                await session.post(f"{base}/chat/completions", json=_with_picture(uncleared))
            assert refused.value.kind == "image_refused" and fake.seen == []
            async with session.post(f"{base}/chat/completions", json=_with_picture(cleared)) as resp:
                return resp.status
    assert run(fake, scenario) == 200 and len(fake.seen) == 1
    assert [(r["caller"], r["destination"], r["provider"], r["outcome"])
            for r in asyncio.run(sl.image_sends(5))] == [
        ("ov_attachments", "cloud_paid", "doubleword", "completed"),
        ("ov_attachments", "cloud_paid", "doubleword", "refused")]


def test_a_batch_carrying_a_picture_nobody_cleared_is_refused_before_its_file_is_uploaded(ledger, approvals):
    fake = FakeDoubleWord()
    body = _with_picture(_picture(3))

    async def scenario(session, base):
        with mc.purpose("generate"):
            async with mc._paid(body, payload={"messages": body["messages"]}, max_output_tokens=400, mode="batch",
                                ttl_s=md.batch_ttl_s("1h"), provider="doubleword"):
                with md.batch_scope():
                    await session.post(f"{base}/files", data=json.dumps({"body": body}).encode())
    with pytest.raises(lane.BrainFault) as refused:
        run(fake, scenario)
    assert refused.value.kind == "image_refused" and fake.seen == []
    assert [state for state, *_ in holds(ledger)] == ["released"]              # nothing was spent


# ================================================================== the finishing money
@pytest.mark.parametrize("closer", [True, False])
def test_a_request_says_whether_its_job_is_getting_closer(ledger, monkeypatch, closer):
    from backend.core.ouroboros.governance import finishing_money
    said, real = [], sl.reserve

    async def may():
        return closer

    async def reserve(*args, task=None, **more):
        said.append(task.finishing)
        return await real(*args, task=task, **more)
    monkeypatch.setattr(finishing_money, "may_use", may)
    monkeypatch.setattr(sl, "reserve", reserve)

    async def scenario(session, base):
        mc.enter("repair", "goal:g1", asked=False)
        async with session.post(f"{base}/chat/completions", json=chat_body()) as resp:
            return resp.status
    assert run(FakeDoubleWord(), scenario) == 200
    assert said == [closer]
