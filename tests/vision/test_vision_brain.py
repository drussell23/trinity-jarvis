"""The assistant's looks at the screen go where the policy says (``vision_brain``): to Claude and
DoubleWord directly while J-Prime is on hold (operator 2026-12-16), each role's two paths hedged.

No screen, network or model is touched: pictures are made here, the ledger is a test file, and
each provider is a stand-in behind the real paid seam.
"""
from __future__ import annotations

import asyncio
import base64
import io
import sqlite3
from types import SimpleNamespace

import pytest

from backend.core import image_egress as ie
from tests.support.painted_stand_in import recorded
from backend.core import leases
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import paid_lanes
from backend.vision import local_vision_client as lvc
from backend.vision import vision_brain as vb
from backend.vision.understand import engine, lanes


def shipped() -> dict:
    from backend.core import policy_file
    return dict(policy_file.section(vb.SECTION) or {})


def png(seed: int = 0) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", (6, 4), (seed % 256, 9, 9)).save(out, format="PNG")
    return recorded(out.getvalue())


def look_at(data: bytes) -> list:
    url = "data:image/png;base64," + base64.b64encode(data).decode("ascii")
    return [{"role": "system", "content": "Answer only what is asked."},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": url}},
                                         {"type": "text", "text": "Where is Save?"}]}]


@pytest.fixture(autouse=True)
def fresh():
    vb.reset_for_tests()
    ie.reset_for_tests()
    leases.SIGHT.reset_for_tests()
    yield
    vb.reset_for_tests()
    ie.reset_for_tests()


# ------------------------------------------------------------------ the policy
def test_the_shipped_policy_puts_looks_on_the_apis_claude_first_and_locating_on_doubleword_first():
    brain = vb.read()
    assert vb.serves_from() == vb.APIS == brain.serves_from
    look, locate = brain.role("look"), brain.role("locate")
    assert (look.primary["via"], look.second["via"]) == ("claude", "doubleword")
    assert (locate.primary["via"], locate.second["via"]) == ("doubleword", "claude")
    assert locate.primary.get("grid") == 1000 and look.primary.get("grid") is None
    assert brain.role(None) is brain.role("look") is brain.role("a_role_nobody_named")
    for role in (look, locate):                         # every job is one the policy prices a model for
        for path in (role.primary, role.second):
            assert lane.job_spec(path["job"])["model"]


def test_no_section_is_j_prime_as_before_and_any_other_word_is_the_apis_to_refuse():
    assert vb.serves_from({}) == vb.APIS               # present, unreadable: never J-Prime by accident
    assert vb.serves_from({"serves_from": "mind"}) == vb.MIND
    assert vb.serves_from({"serves_from": "API"}) == vb.APIS
    with pytest.raises(vb.BrainUnreadable, match="serves_from"):
        vb.read({**shipped(), "serves_from": "API"})


def test_with_no_section_at_all_the_mind_answers(monkeypatch):
    monkeypatch.setattr(vb, "_section", lambda: None)
    assert vb.serves_from() == vb.MIND


def _roles(**change):
    found = shipped()
    roles = {name: dict(value) for name, value in found["roles"].items()}
    roles["look"] = {**roles["look"], **change}
    return {**found, "roles": roles}


def test_a_conversation_keeps_its_instruction_on_both_lanes():
    said = ({"role": "system", "content": "Describe the screen."},
            {"role": "user", "content": [{"type": "text", "text": "what is open?"}]})
    asked = lanes.Conversation(said, max_tokens=64)
    assert asked.openai() == [dict(m) for m in said]
    assert asked.claude()["system"] == [{"type": "text", "text": "Describe the screen."}]
    assert [m["role"] for m in asked.claude()["messages"]] == ["user"]


@pytest.mark.parametrize("change, said", [
    ({"answer_timeout_s": None}, "answer_timeout_s"),
    ({"first_token_timeout_s": 99}, "first_token_timeout_s <= answer_timeout_s"),
    ({"first_token_timeout_s": 0}, "0 < first_token_timeout_s"),
    ({"roles": {}}, "needs roles"),
    ({"hedge": None}, "needs roles"),
    ({"role_default": "stare"}, "role_default"),
    ({"roles": {"look": "Haiku"}}, "roles.look names a primary and a second path"),
])
def test_a_malformed_section_lets_no_look_leave_and_says_why(change, said):
    with pytest.raises(vb.BrainUnreadable, match=said):
        vb.read({**shipped(), **change})


@pytest.mark.parametrize("path, said", [
    ({"via": "carrier_pigeon", "job": "screen_observation"}, "needs via"),
    ({"via": "claude", "job": " "}, "needs via"),
    ({"via": "claude", "job": "screen_observation", "grid": True}, "grid"),
    ({"via": "claude", "job": "screen_observation", "grid": 0}, "grid"),
    ({"via": "claude", "job": "screen_observation", "grid": 1.5}, "grid"),
])
def test_a_path_must_name_a_way_and_a_job_and_any_grid_is_a_whole_number(path, said):
    with pytest.raises(vb.BrainUnreadable, match=said):
        vb.read(_roles(primary=path))


def test_a_roles_own_hedge_is_checked_too():
    with pytest.raises(vb.BrainUnreadable, match="roles.look.hedge"):
        vb.read(_roles(hedge={"min_samples": 2}))
    own = vb.read(_roles(hedge={"cold_hedge_s": 9.0})).role("look").hedge
    assert own.cold_hedge_s == 9.0 and own.quantile == shipped()["hedge"]["quantile"]


# ------------------------------------------------------------------ asking (paths stood in)
def answered(text="Save is top right", outcome="ok", model="m"):
    return lanes.Answer(outcome=outcome, text=text if outcome == "ok" else "", model=model, usage={"input": 3})


def paths(monkeypatch, *, primary, second=None):
    asked = []

    async def ask_path(path, question, bounds, job):
        asked.append((path["via"], job, question, bounds))
        return primary if len(asked) == 1 else (second or answered("second"))
    monkeypatch.setattr(engine, "ask_path", ask_path)
    return asked


def test_a_look_is_asked_whole_as_mind_role_on_its_first_path(monkeypatch):
    asked = paths(monkeypatch, primary=answered())
    seen = asyncio.run(vb.ask(look_at(png(1)), max_tokens=120, role="look"))
    assert (seen.lane, seen.role, seen.grid, seen.answer.text) == ("primary", "look", None, "Save is top right")
    via, job, question, bounds = asked[0]
    assert (via, job, len(asked)) == ("claude", "mind:look", 1)
    assert isinstance(question, lanes.Conversation) and question.max_tokens == 120
    assert list(question.messages) == look_at(png(1))
    assert bounds.answer_timeout_s == vb.read().answer_timeout_s


def test_a_first_path_that_fails_is_answered_by_the_second_with_the_seconds_grid(monkeypatch):
    asked = paths(monkeypatch, primary=answered(outcome="lane_off"), second=answered("from DoubleWord"))
    seen = asyncio.run(vb.ask(look_at(png(2)), max_tokens=60, role="look"))
    assert (seen.lane, seen.grid, seen.answer.text) == ("second", 1000, "from DoubleWord")
    assert [via for via, *_ in asked] == ["claude", "doubleword"]
    assert {job for _via, job, *_ in asked} == {"mind:look"}


def test_locating_asks_doubleword_first_on_its_grid(monkeypatch):
    asked = paths(monkeypatch, primary=answered('{"x": 500, "y": 40}'))
    seen = asyncio.run(vb.ask(look_at(png(3)), max_tokens=60, role="locate"))
    assert (asked[0][0], asked[0][1], seen.grid) == ("doubleword", "mind:locate", 1000)


def test_a_role_nobody_named_is_asked_as_the_default(monkeypatch):
    asked = paths(monkeypatch, primary=answered())
    seen = asyncio.run(vb.ask(look_at(png(4)), max_tokens=60, role="deep"))
    assert (seen.role, asked[0][1]) == ("look", "mind:look")


def test_each_role_keeps_one_hedge_that_learns(monkeypatch):
    paths(monkeypatch, primary=answered())
    asyncio.run(vb.ask(look_at(png(5)), max_tokens=60, role="look"))
    paths(monkeypatch, primary=answered())
    asyncio.run(vb.ask(look_at(png(6)), max_tokens=60, role="look"))
    brain = vb.read()
    hedge = vb._hedge_for(brain.role("look"))
    assert hedge.tail.count == 2 and vb._hedge_for(brain.role("locate")) is not hedge


# ------------------------------------------------------------------ the client
@pytest.fixture
def cleared(monkeypatch):
    """The screen gate lets the look's pictures leave (its own tests are its)."""
    from backend.core import frame_gate
    verdict = SimpleNamespace(allowed=True, caller="mind", profile="tainted_fields",
                              reason=SimpleNamespace(value="clean"), detail="")
    monkeypatch.setattr(frame_gate, "evaluate_frame_egress", lambda caller, facts: verdict)
    return verdict


def client(monkeypatch):
    found = lvc.LocalVisionClient(model="")
    monkeypatch.setattr(lvc, "_mind_declared", lambda: False)        # no J-Prime anywhere
    monkeypatch.setattr(found, "_post", lambda *a, **k: pytest.fail("a look on the APIs was sent to J-Prime"))
    return found


def test_with_no_mind_the_client_still_sees_through_the_apis(monkeypatch, cleared):
    monkeypatch.delenv("JARVIS_LOCAL_VISION_ENABLED", raising=False)
    found = client(monkeypatch)
    assert found.enabled and found.why_disabled() == ""
    seen = vb.Looked(answered("A Save dialog", model="claude-haiku-5-5"), "look", "primary", None)

    async def ask(messages, *, max_tokens, role):
        assert (role, max_tokens) == ("look", 90)
        return seen
    monkeypatch.setattr(vb, "ask", ask)
    out = asyncio.run(found.chat(look_at(png(7)), max_tokens=90, role="look"))
    assert (out.ok, out.text, out.model, out.grid, out.role, out.usage) == (
        True, "A Save dialog", "claude-haiku-5-5", None, "look", {"input": 3})


def test_an_unanswered_look_is_a_failure_naming_how_it_ended(monkeypatch, cleared):
    found = client(monkeypatch)

    async def ask(messages, *, max_tokens, role):
        return vb.Looked(lanes.Answer(outcome="spend_cap", detail="today's cap", model="m"), "look", "second", 1000)
    monkeypatch.setattr(vb, "ask", ask)
    out = asyncio.run(found.chat(look_at(png(8)), max_tokens=90))
    assert (out.ok, out.error, out.role) == (False, "spend_cap: today's cap", "look")


def test_an_unreadable_policy_sends_nothing_and_says_so(monkeypatch, cleared):
    found = client(monkeypatch)
    monkeypatch.setattr(vb, "_section", lambda: {"serves_from": "apis"})
    out = asyncio.run(found.chat(look_at(png(9)), max_tokens=90))
    assert out.ok is False and out.error.startswith("policy: ")


def test_a_withheld_look_asks_no_one(monkeypatch):
    from backend.core import frame_gate
    found = client(monkeypatch)
    verdict = SimpleNamespace(allowed=False, caller="mind", profile="tainted_fields",
                              reason=SimpleNamespace(value="secret_field"), detail="a password field")
    monkeypatch.setattr(frame_gate, "evaluate_frame_egress", lambda caller, facts: verdict)
    monkeypatch.setattr(vb, "ask", lambda *a, **k: pytest.fail("a withheld look was asked"))
    out = asyncio.run(found.chat(look_at(png(10)), max_tokens=90))
    assert (out.ok, out.error) == (False, "withheld: a password field")


# ------------------------------------------------------------------ end to end, the real seam
class DoubleWord:
    def __init__(self):
        self.bodies = []

    async def stream_completion(self, body, **kw):
        self.bodies.append(body)
        yield SimpleNamespace(content='{"x": 512, "y": 88}', reasoning="", final=False)
        yield SimpleNamespace(content="", reasoning="", final=True, finish_reason="stop",
                              usage={"prompt_tokens": 700, "completion_tokens": 9})


@pytest.fixture
def world(tmp_path, monkeypatch):
    from tests.support import fake_credentials as fake
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_DW_DAILY_CAP_USD", "JARVIS_DW_ENABLED", "JARVIS_CLAUDE_ENABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_PROVIDER_DOUBLEWORD_DISABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "JARVIS_LOCAL_VISION_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(True, "test"))
    yield path
    asyncio.run(sl.close_ledger())


def test_a_located_control_goes_to_doubleword_through_the_seam_cleared_logged_and_held(world, monkeypatch):
    provider = DoubleWord()
    monkeypatch.setattr(lane, "provider_for", lambda _decision: provider)
    found = client(monkeypatch)
    picture = png(11)
    out = asyncio.run(found.chat(look_at(picture), max_tokens=60, role="locate"))   # the real screen gate
    assert (out.ok, out.text, out.grid, out.role) == (True, '{"x": 512, "y": 88}', 1000, "locate")
    assert out.model == lane.job_spec("screen_locate")["model"]
    sent = provider.bodies[0]["messages"][1]["content"][0]["image_url"]["url"]
    assert base64.b64decode(sent.split(",", 1)[1]) == picture                       # the cleared bytes, whole
    [row] = asyncio.run(sl.image_sends(5))
    assert (row["caller"], row["destination"], row["provider"], row["outcome"]) == (
        "mind", ie.CLOUD, "doubleword", "completed")
    db = sqlite3.connect(str(world))
    assert db.execute("SELECT job, state FROM holds").fetchall() == [("mind:locate", "settled")]
    db.close()
