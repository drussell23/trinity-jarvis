"""Batch 0b-2b part 2a: a task's own cloud budget, Claude's tool and streaming
calls through the seam, and the hands' and computer use's Claude calls moved
behind it.

Nothing here reaches a provider: Anthropic's client is a stand-in; the
ledger is in ``tmp_path``.
"""
from __future__ import annotations

import ast
import asyncio
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import paid_prices as pp
from backend.core import secret_vault as sv
from backend.core import spend_ledger as sl
from backend.core import task_budget as tb
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import paid_lanes
from tests.support import fake_credentials as fake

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


def holds(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    found = db.execute("SELECT model, job, state, task_id FROM holds").fetchall()
    db.close()
    return found


def caps(monkeypatch, soft, hard, calls):
    monkeypatch.setattr(tb, "limits", lambda profile=None: (soft, hard, calls))


# ------------------------------------------------------------------ the task's own pool
def test_the_policy_names_the_task_limits():
    soft, hard, calls = tb.limits()
    assert 0 < soft <= hard and calls >= 1


def test_a_step_inside_a_task_shares_its_budget_and_forks_draw_from_one_pool(ledger, monkeypatch):
    caps(monkeypatch, soft=0.5, hard=1.0, calls=40)

    async def go():
        with tb.task_scope("t1") as outer:
            with tb.task_scope("ignored") as inner:
                assert inner is outer                            # a step inside a task is that task

            async def fork():
                assert tb.current() is outer                     # a child task inherits the same object
                return await sl.reserve("claude", "claude-haiku-5-5", job="fork", usd=0.3, task=outer.caps)
            results = await asyncio.gather(*[fork() for _ in range(5)], return_exceptions=True)
        return results
    results = asyncio.run(go())
    held = [r for r in results if isinstance(r, sl.Hold)]
    refused = [r for r in results if isinstance(r, sl.TaskBudgetExhausted)]
    assert len(held) == 3 and len(refused) == 2                  # 3 x $0.30 fits $1.00; the rest do not
    assert refused[0].reason == sl.TASK_EXHAUSTED


def test_a_task_has_a_most_cloud_calls(ledger, monkeypatch):
    task = sl.TaskCaps("t2", soft_usd=10, hard_usd=10, max_calls=2)

    async def go():
        first = await sl.reserve("claude", "claude-haiku-5-5", job="j", usd=0.001, task=task)
        second = await sl.reserve("claude", "claude-haiku-5-5", job="j", usd=0.001, task=task)
        await sl.release(first, "never sent")                    # a released call does not count
        third = await sl.reserve("claude", "claude-haiku-5-5", job="j", usd=0.001, task=task)
        with pytest.raises(sl.TaskBudgetExhausted):
            await sl.reserve("claude", "claude-haiku-5-5", job="j", usd=0.001, task=task)
        return second, third
    second, third = asyncio.run(go())
    assert second.conserve is True and third.conserve is True    # the last call allowed: conserve


def test_past_the_soft_cap_a_task_conserves_and_its_jobs_use_the_cheaper_model(ledger, monkeypatch):
    caps(monkeypatch, soft=0.0, hard=5.0, calls=40)
    calls = []

    class Messages:
        async def create(self, **body):
            calls.append(body["model"])
            return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")],
                                   usage={"input_tokens": 10, "output_tokens": 2})
    monkeypatch.setattr(lane, "claude_client", lambda: SimpleNamespace(messages=Messages()))

    async def go():
        with tb.task_scope("t3") as task:
            assert lane.job_model("hands_vision") == ("claude", "claude-sonnet-5-5")
            await lane.claude_message("hands_vision", [{"role": "user", "content": "x"}], max_tokens=10)
            assert task.conserving
            assert lane.job_model("hands_vision") == ("claude", "claude-haiku-5-5")
            await lane.claude_message("hands_vision", [{"role": "user", "content": "x"}], max_tokens=10)
            assert lane.job_model("screen_observation") == ("claude", "claude-haiku-5-5")   # no cheaper: unchanged
    asyncio.run(go())
    assert calls == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    assert [(m, t) for m, _j, _s, t in holds(ledger)] == [("claude-sonnet-5-5", "t3"), ("claude-haiku-5-5", "t3")]


def test_the_hard_cap_is_said_honestly_and_nothing_is_sent(ledger, monkeypatch):
    caps(monkeypatch, soft=0.0, hard=0.0, calls=40)
    sent = []
    monkeypatch.setattr(lane, "claude_client", lambda: sent.append("client"))

    async def go():
        with tb.task_scope("t4") as task:
            with pytest.raises(lane.BrainFault) as fault:
                await lane.claude_message("hands_vision", [{"role": "user", "content": "x"}], max_tokens=10)
            return fault.value, task.conserving
    fault, conserving = asyncio.run(go())
    assert fault.kind == "task_budget_exhausted" and "stop" in fault.spoken and conserving and sent == []


def test_a_conserving_task_stops_its_vision_loops_after_the_turn():
    from backend.vision import lean_loop
    assert lean_loop._budget_stop(2, []) is None                 # no task: carry on
    with tb.task_scope("t5") as task:
        assert lean_loop._budget_stop(2, []) is None
        task.conserve()
        assert lean_loop._budget_stop(1, []) is None             # the turn it is in finishes
        stop = lean_loop._budget_stop(3, [{"a": 1}])
    assert stop["stopped"] == "task_budget_soft_cap" and stop["turns"] == 2 and stop["success"] is False


def test_the_ledger_says_its_schema_version_for_other_writers(ledger):
    asyncio.run(sl.standing("claude"))
    db = sqlite3.connect(str(ledger))
    version = db.execute("PRAGMA user_version").fetchone()[0]
    columns = {row[1] for row in db.execute("PRAGMA table_info(holds)")}
    db.close()
    assert version == sl.SCHEMA_VERSION and "task_id" in columns


def test_an_older_ledger_file_is_brought_forward(ledger):
    ledger.parent.mkdir(parents=True)
    db = sqlite3.connect(str(ledger))
    db.executescript("""CREATE TABLE holds (id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL,
        job TEXT NOT NULL, mode TEXT NOT NULL, day TEXT NOT NULL, reserved_usd REAL NOT NULL, actual_usd REAL,
        state TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_started_at REAL, created_at REAL NOT NULL,
        expires_at REAL NOT NULL, closed_at REAL, detail TEXT NOT NULL DEFAULT '');""")
    db.close()
    asyncio.run(sl.reserve("claude", "claude-haiku-5-5", job="j", usd=0.01, task=sl.TaskCaps("t6", 1, 1, 5)))
    assert [t for _m, _j, _s, t in holds(ledger)] == ["t6"]


# ------------------------------------------------------------------ Claude through the seam: tools, betas, SSE
def test_a_job_with_a_beta_goes_through_the_beta_client_with_its_tools(ledger, monkeypatch):
    seen = {}

    class Beta:
        async def create(self, **body):
            seen.update(body)
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="computer", input={})],
                                   usage={"input_tokens": 500, "output_tokens": 40})
    monkeypatch.setattr(lane, "claude_client", lambda: SimpleNamespace(beta=SimpleNamespace(messages=Beta())))
    spec = lane.job_spec("computer_use")
    tools = [{"type": spec["computer_use_tool_version"], "name": "computer", "display_width_px": 1280, "display_height_px": 800}]
    response = asyncio.run(lane.claude_request("computer_use", {"system": "s", "messages": [{"role": "user", "content": "g"}]},
                                               max_tokens=100, tools=tools))
    assert response.content[0].type == "tool_use"
    assert seen["model"] == spec["model"] and seen["betas"] == [spec["beta"]] and seen["tools"] == tools
    [(model, job, state, _t)] = holds(ledger)
    assert (model, job, state) == (spec["model"], "computer_use", "settled")


class StreamStandIn:
    """Anthropic's stream: message_start with the prompt's usage, text deltas, the final message."""

    def __init__(self, deltas, *, stall_after=None):
        self.deltas, self.stall_after = deltas, stall_after

    def __call__(self, **body):
        self.body = body
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self._events()

    async def _events(self):
        yield SimpleNamespace(type="message_start", message=SimpleNamespace(usage={"input_tokens": 800, "output_tokens": 1}))
        for i, text in enumerate(self.deltas):
            if self.stall_after is not None and i >= self.stall_after:
                await asyncio.sleep(30)
            yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(text=text))

    async def get_final_message(self):
        return SimpleNamespace(usage={"input_tokens": 800, "output_tokens": 12}, stop_reason="max_tokens")


def _stream_client(monkeypatch, stand_in):
    monkeypatch.setattr(lane, "claude_client", lambda: SimpleNamespace(messages=SimpleNamespace(stream=stand_in)))


def test_a_streamed_answer_arrives_as_it_is_written_and_settles_to_its_final_usage(ledger, monkeypatch):
    stand_in = StreamStandIn(["The ", "weather ", "is clear."])
    _stream_client(monkeypatch, stand_in)

    async def go():
        return [part async for part in lane.claude_stream("screen_observation", [{"role": "user", "content": "x"}],
                                                          max_tokens=200)]
    from backend.core.speech_segments import Ended

    pieces = asyncio.run(go())
    assert pieces[:-1] == ["The ", "weather ", "is clear."]
    # It ends as the local lane ends its streams: text-free, saying why it stopped.
    assert isinstance(pieces[-1], Ended) and pieces[-1] == "" and pieces[-1].reason == "max_tokens"
    assert pieces[-1].cut
    db = sqlite3.connect(str(ledger))
    [(state, actual)] = db.execute("SELECT state, actual_usd FROM holds").fetchall()
    db.close()
    assert state == "settled" and actual == pytest.approx((800 * 0.10 + 12 * 0.50) / M)


def test_a_stream_the_listener_stops_settles_to_what_it_wrote(ledger, monkeypatch):
    _stream_client(monkeypatch, StreamStandIn(["one ", "two ", "never"], stall_after=2))

    async def go():
        async def listen():
            async for _part in lane.claude_stream("screen_observation", [{"role": "user", "content": "x"}],
                                                  max_tokens=2000):
                pass
        task = asyncio.ensure_future(listen())
        await asyncio.sleep(0.3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    db = sqlite3.connect(str(ledger))
    [(state, reserved, actual)] = db.execute("SELECT state, reserved_usd, actual_usd FROM holds").fetchall()
    db.close()
    written = len("one two ".encode())
    assert state == "settled" and actual == pytest.approx((800 * 0.10 + written * 0.50) / M) and actual < reserved


# ------------------------------------------------------------------ the migrated call sites
SITES = {
    "backend/vision/lean_loop.py": {"hands_vision", "computer_use"},
    "backend/neural_mesh/agents/native_app_control_agent.py": {"native_control_plan", "native_control_act"},
}


@pytest.mark.parametrize("rel", sorted(SITES))
def test_each_migrated_site_asks_the_seam_for_its_job_and_holds_no_client(rel):
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    jobs = {n.args[0].value for n in ast.walk(tree) if isinstance(n, ast.Call)
            and ast.unparse(n.func).endswith(("claude_message", "claude_request", "job_spec"))
            and n.args and isinstance(n.args[0], ast.Constant)}
    assert jobs == SITES[rel]
    names = {ast.unparse(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    assert not {c for c in names if c.endswith("AsyncAnthropic") or c.endswith("Anthropic")}
    strings = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
    assert "ANTHROPIC_API_KEY" not in strings and not [s for s in strings if s.startswith("claude-")]


@pytest.mark.parametrize("job", ["hands_vision", "native_control_act", "computer_use"])
def test_every_migrated_vision_job_withholds_its_frame_after_a_secret_is_typed(ledger, monkeypatch, job):
    """#70996's rule, for each job the hands and computer use now send through
    the seam: once this turn has typed a secret, no screenshot leaves."""
    touched = []
    monkeypatch.setattr(lane, "claude_client", lambda: touched.append(job))
    image = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "AAAA"}}

    async def go():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            with pytest.raises(lane.BrainFault) as fault:
                await lane.claude_request(job, {"messages": [{"role": "user", "content": [image]}]}, max_tokens=10)
            return fault.value
    fault = asyncio.run(go())
    assert fault.kind == "unsanitized" and "no screenshot" in fault.detail and touched == [] and holds(ledger) == []


def test_the_agentic_vision_fallback_is_withheld_too(ledger, monkeypatch):
    from backend.vision import lean_loop
    touched = []
    monkeypatch.setattr(lane, "claude_client", lambda: touched.append("client"))
    loop = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)

    async def go():
        with sv.turn_scope() as vault:
            vault.taint("p1", 812, 3021)
            return await loop._agentic_ask_claude("system", [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}}])
    assert asyncio.run(go()) is None and touched == [] and holds(ledger) == []


def test_every_job_the_hands_name_is_priced():
    import yaml
    policy = yaml.safe_load((REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text())
    for job, entry in policy["assistant_models"]["jobs"].items():
        for model in filter(None, (entry["model"], entry.get("conserve"))):
            assert pp.price_of(entry["provider"], model) is not None, (job, model)


def test_only_a_content_delta_is_relayed_as_words():
    """A server-sent event of any other kind is never read as what the model
    wrote, whatever its delta carries (``message_delta`` closes the message)."""
    counted = []
    paid = SimpleNamespace(emitted=counted.append, report_input=lambda usage: None)
    closing = SimpleNamespace(type="message_delta", delta=SimpleNamespace(text="not an answer", stop_reason="end_turn"))
    assert lane._relay_stream_event(paid, closing) == "" and counted == []
    words = SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(text="an answer"))
    assert lane._relay_stream_event(paid, words) == "an answer" and counted == ["an answer"]
