"""The sight benchmark's level 3 (understand): what a model is shown and asked, how its answer
is judged, and that every paid call leaves through the one paid seam, inside the run's cap.

Nothing here reaches a provider: the paid seam and the spend ledger are the real ones, and
the providers behind them are stand-ins. No screen is captured and no window is opened.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest

from backend.core import spend_ledger as sl
from backend.core import task_budget
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import paid_lanes
from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import ask, budget, level2, level3, rows, settings
from scripts.benchmarks.sight.settings import Refused

W, H = 400, 200
TEXTS = (("Save changes to report.txt?", (40, 40, 240, 20)), ("Cancel", (60, 120, 60, 20)),
         ("Save", (200, 120, 50, 20)))


def picture(step=1, changed=(190, 110, 80, 40)):
    pixels = np.full((H, W, 4), 30, dtype=np.uint8)
    pixels[:, :, 0] = 200                                # B, so a swapped channel order shows
    return level2.Picture(step, f"change {step}", pixels, TEXTS, changed)


def jpeg_size(data: bytes):
    from PIL import Image
    return Image.open(io.BytesIO(data)).size


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The real ledger in a folder of its own, both lanes switched on, a key that opens nothing."""
    from tests.support import fake_credentials as fake
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_DW_DAILY_CAP_USD", "JARVIS_DW_ENABLED", "JARVIS_CLAUDE_ENABLED", "JARVIS_CLAUDE_DAILY_CAP_USD",
                "JARVIS_PROVIDER_DOUBLEWORD_DISABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", paid_lanes.MASTER_ENV,
                "JARVIS_DW_SERVICE_TIER_ENABLED", "JARVIS_DW_RT_SERVICE_TIER", "JARVIS_DW_REASONING_EFFORT"):
        monkeypatch.delenv(env, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(True, "test"))
    yield path
    asyncio.run(sl.close_ledger())


def holds(path):
    if not path.exists():
        return []
    db = sqlite3.connect(str(path))
    try:
        return [(job, state, actual) for job, state, actual in
                db.execute("SELECT job, state, actual_usd FROM holds ORDER BY rowid")]
    finally:
        db.close()


def in_run(coro_fn):
    async def go():
        with budget.run_scope("r1"):
            return await coro_fn()
    return asyncio.run(go())


def a_question(role="look"):
    return ask.Asked(role, "Answer only what is asked.", "Write out all the text.", b"\xff\xd8jpeg", 300)


class DoubleWord:
    """The provider behind the lane: says what it was sent, then answers (or fails as told)."""

    def __init__(self, *, cached=0, fails=None, waits=0.0, finish="stop"):
        self.bodies, self.cached, self.fails, self.waits, self.finish = [], cached, fails, waits, finish

    async def stream_completion(self, body, **kw):
        self.bodies.append((body, kw))
        if self.fails is not None:
            raise self.fails
        await asyncio.sleep(self.waits)
        yield SimpleNamespace(content="", reasoning="hm", final=False)
        yield SimpleNamespace(content="Save changes", reasoning="", final=False)
        yield SimpleNamespace(content=" to report.txt?", reasoning="", final=False)
        yield SimpleNamespace(content="", reasoning="", final=True, finish_reason=self.finish, usage={
            "prompt_tokens": 900, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": self.cached}})


@pytest.fixture
def doubleword(world, monkeypatch):
    def install(**kw):
        stand_in = DoubleWord(**kw)
        monkeypatch.setattr(lane, "provider_for", lambda _decision: stand_in)
        return stand_in
    return install


DW_PATH = {"via": "doubleword", "model": "Qwen/Qwen3.6-35B-A3B-FP8", "effort": "none", "grid": 1000}


# ------------------------------------------------------------------ ask: DoubleWord direct
def test_a_doubleword_answer_is_streamed_through_the_paid_seam_and_says_when_it_began(world, doubleword):
    from backend.core import paid_prices
    provider = doubleword()
    answer = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert (answer.outcome, answer.text, answer.model) == ("ok", "Save changes to report.txt?", DW_PATH["model"])
    stages = answer.stages
    assert 0 <= stages["held_ms"] <= stages["first_reasoning_ms"] <= stages["ttft_ms"] <= stages["total_ms"]
    assert answer.usage == {"input": 900, "output": 20, "cache_read": 0, "cache_write": 0}
    assert answer.cache_state == "cold"
    price = paid_prices.price_of("doubleword", DW_PATH["model"])
    assert answer.usd == pytest.approx(price.cost(paid_prices.Usage(input=900, output=20), "realtime"))
    assert holds(world) == [("sight_bench:dw_look", "settled", pytest.approx(answer.usd))]
    body, how = provider.bodies[0]
    assert (body["model"], body["max_tokens"], body["reasoning_effort"]) == (DW_PATH["model"], 300, "none")
    assert body["service_tier"] == "priority"            # asked on the realtime tier, and priced as it
    picture_part, words = body["messages"][1]["content"]
    assert base64.b64decode(picture_part["image_url"]["url"].split(",", 1)[1]) == b"\xff\xd8jpeg"
    assert words == {"type": "text", "text": "Write out all the text."}
    assert body["messages"][0] == {"role": "system", "content": "Answer only what is asked."}
    assert how["first_chunk_timeout_s"] == settings.number("understand", "first_token_timeout_s")


def test_a_prompt_the_provider_read_from_its_cache_is_a_warm_row(world, doubleword):
    doubleword(cached=600)
    answer = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert answer.cache_state == "warm" and answer.usage["cache_read"] == 600 and answer.usage["input"] == 300
    assert ask.Answer().cache_state == ""                # no report: neither


def test_an_answer_that_stopped_at_its_token_limit_says_so(world, doubleword, monkeypatch):
    doubleword(finish="length")
    cut = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert (cut.outcome, cut.finish, cut.cut_short) == ("ok", "length", True)
    doubleword()
    whole = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert (whole.finish, whole.cut_short) == ("stop", False)
    client = Claude()
    monkeypatch.setattr(lane, "claude_client", lambda: client)
    claude = in_run(lambda: ask.ask("claude_observe", {"via": "claude", "job": "screen_observation"}, a_question()))
    assert (claude.finish, claude.cut_short) == ("max_tokens", True)


def test_a_call_that_does_not_fit_the_runs_cap_is_never_sent(world, doubleword, monkeypatch):
    provider = doubleword()
    monkeypatch.setattr(task_budget, "limits", lambda profile=None: (1e-9, 1e-9, 100))
    with pytest.raises(budget.Capped):
        in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert provider.bodies == [] and all(state != "settled" for _job, state, _usd in holds(world))


def test_a_provider_that_refuses_is_the_rows_outcome_and_costs_nothing(world, doubleword):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError
    doubleword(fails=DoublewordInfraError("stream HTTP 429: slow down", status_code=429))
    answer = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert answer.outcome == "rate_limited" and "429" in answer.detail and answer.usd is None
    assert [state for _job, state, _usd in holds(world)] == ["released"]


def test_an_answer_that_takes_too_long_is_a_timeout_and_its_hold_is_closed(world, doubleword, monkeypatch):
    doubleword(waits=5.0)
    real = settings.number
    monkeypatch.setattr(settings, "number", lambda *p: 0.05 if p[-1] == "answer_timeout_s" else real(*p))
    answer = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert answer.outcome == "timeout" and answer.stages["total_ms"] < 2000
    assert [state for _job, state, _usd in holds(world)] == ["released"]      # nothing came back: not billed


def test_a_lane_that_is_switched_off_is_said_and_nothing_is_sent(world, doubleword, monkeypatch):
    provider = doubleword()
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(False, "switched off"))
    answer = in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))
    assert answer.outcome == "lane_off" and provider.bodies == [] and holds(world) == []


def test_a_live_session_being_served_ends_the_run(world, doubleword, monkeypatch):
    doubleword(fails=lane.BrainFault("yield_to_live", "a voice turn", waits_s=3.0))
    with pytest.raises(Refused, match="live session"):
        in_run(lambda: ask.ask("dw_look", DW_PATH, a_question()))


# ------------------------------------------------------------------ ask: Claude direct
class Claude:
    def __init__(self, thinks=False, silent=False):
        self.asked, self.thinks, self.silent = [], thinks, silent
        self.messages = SimpleNamespace(stream=self._stream)

    def _stream(self, **request):
        self.asked.append(request)
        usage = SimpleNamespace(input_tokens=40, output_tokens=6, cache_read_input_tokens=1200,
                                cache_creation_input_tokens=0)
        events = [SimpleNamespace(type="message_start", message=SimpleNamespace(usage=usage)),
                  *([SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(thinking="hm"))]
                    if self.thinks else []),
                  *([] if self.silent else [
                      SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(text='{"x": 220,')),
                      SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(text=' "y": 130}'))])]

        class Stream:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def __aiter__(self):
                for event in events:
                    yield event

            async def get_final_message(self):
                return SimpleNamespace(usage=usage, stop_reason="max_tokens")
        return Stream()


def test_a_claude_answer_is_asked_of_the_policys_model_for_that_job_with_the_instruction_marked_for_the_cache(
        world, monkeypatch):
    client = Claude()
    monkeypatch.setattr(lane, "claude_client", lambda: client)
    answer = in_run(lambda: ask.ask("claude_observe", {"via": "claude", "job": "screen_observation"},
                                    a_question("locate")))
    model = lane.job_spec("screen_observation")["model"]
    assert (answer.outcome, answer.text, answer.model) == ("ok", '{"x": 220, "y": 130}', model)
    assert answer.cache_state == "warm" and answer.usage == {"input": 40, "output": 6, "cache_read": 1200,
                                                             "cache_write": 0}
    assert answer.usd > 0 and holds(world) == [("sight_bench:claude_observe", "settled", pytest.approx(answer.usd))]
    request = client.asked[0]
    assert (request["model"], request["max_tokens"]) == (model, 300)
    assert request["system"] == [{"type": "text", "text": "Answer only what is asked.",
                                  "cache_control": {"type": "ephemeral"}}]
    image, words = request["messages"][0]["content"]
    assert image["source"]["media_type"] == "image/jpeg"
    assert base64.b64decode(image["source"]["data"]) == b"\xff\xd8jpeg"
    assert words["text"] == "Write out all the text." and "ttft_ms" in answer.stages
    # Asked as the policy asks the benchmark's job, as that model accepts it: no thinking, least effort.
    from backend.core import claude_lane_transport, model_profile
    how = claude_lane_transport.how_asked("sight_bench:claude_observe")
    assert (how["thinking"], how["effort"]) == ("disabled", "low")
    assert request["thinking"] == {"type": model_profile.profile(model).thinking_off}
    assert request["extra_body"] == {"output_config": {"effort": "low"}}


def test_a_claude_answer_that_was_all_thinking_says_so(world, monkeypatch):
    monkeypatch.setattr(lane, "claude_client", lambda: Claude(thinks=True, silent=True))
    spent = in_run(lambda: ask.ask("claude_observe", {"via": "claude", "job": "screen_observation"}, a_question()))
    assert spent.outcome == "reasoning_only" and "ttft_ms" not in spent.stages and spent.usd > 0
    monkeypatch.setattr(lane, "claude_client", lambda: Claude(silent=True))
    nothing = in_run(lambda: ask.ask("claude_observe", {"via": "claude", "job": "screen_observation"}, a_question()))
    assert nothing.outcome == "empty"


# ------------------------------------------------------------------ ask: the Mind, as live
class Mind:
    enabled, base_url = True, "http://mind.invalid/v1"
    found = None
    asked = []

    def why_disabled(self):
        return "no Mind is declared"

    async def chat(self, messages, **kw):
        type(self).asked.append((messages, kw))
        if isinstance(type(self).found, BaseException):
            raise type(self).found
        return type(self).found


@pytest.fixture
def mind(world, monkeypatch):
    from backend.vision import local_vision_client as lvc
    Mind.asked, Mind.enabled = [], True
    monkeypatch.setattr(lvc, "LocalVisionClient", Mind)
    return lvc


MIND_PATH = {"via": "mind", "priced_as": {"look": "Qwen/Qwen3.6-35B-A3B-FP8", "locate": "Qwen/Qwen3.8-27B-FP8"}}


def test_a_call_through_the_mind_is_held_first_and_settled_at_what_the_mind_reports(world, mind):
    from backend.core import paid_prices
    Mind.found = mind.VisionAnswer(ok=True, text="Save", model="Qwen/Qwen3.6-35B-A3B-FP8", latency_ms=800.0,
                                   grid=1000, usage={"prompt_tokens": 700, "completion_tokens": 5})
    answer = in_run(lambda: ask.ask("mind", MIND_PATH, a_question()))
    price = paid_prices.price_of("doubleword", "Qwen/Qwen3.6-35B-A3B-FP8")
    assert (answer.outcome, answer.text, answer.grid) == ("ok", "Save", 1000) and "ttft_ms" not in answer.stages
    assert answer.usd == pytest.approx(price.cost(paid_prices.Usage(input=700, output=5)))
    assert holds(world) == [("sight_bench", "settled", pytest.approx(answer.usd))]
    messages, how = Mind.asked[0]
    assert how == {"max_tokens": 300, "priority": "foreground", "role": "look"} and messages == ask.openai_messages(
        a_question())


def test_a_mind_that_reports_no_usage_is_settled_at_the_most_it_could_cost_and_one_that_sent_nothing_at_nothing(
        world, mind):
    Mind.found = mind.VisionAnswer(ok=False, error="http_500: boom", model="jarvis-mind")
    failed = in_run(lambda: ask.ask("mind", MIND_PATH, a_question()))
    assert failed.outcome == "mind_http_500" and failed.usd > 0          # it may have been billed
    Mind.found = mind.VisionAnswer(ok=False, error="withheld: a secret may be on screen")
    withheld = in_run(lambda: ask.ask("mind", MIND_PATH, a_question()))
    assert withheld.outcome == "mind_withheld" and withheld.usd is None
    assert [state for _job, state, _usd in holds(world)] == ["settled", "released"]


def test_a_mind_call_that_is_cut_is_settled_at_the_most_it_could_have_cost(world, mind):
    Mind.found = ConnectionResetError("the Mind hung up")        # sent, and how far it got is not known
    cut = in_run(lambda: ask.ask("mind", MIND_PATH, a_question()))
    assert cut.outcome != "ok" and cut.usd is None
    ((job, state, usd),) = holds(world)
    assert (job, state) == ("sight_bench", "settled") and usd > 0


def test_no_mind_to_ask_is_said_and_nothing_is_held(world, mind):
    Mind.enabled = False
    answer = in_run(lambda: ask.ask("mind", MIND_PATH, a_question()))
    assert (answer.outcome, answer.detail) == ("not_configured", "no Mind is declared") and holds(world) == []
    assert asyncio.run(ask.mind_reachable()) == "no Mind is declared"


def test_a_mind_call_outside_any_run_is_refused(world, mind):
    with pytest.raises(Refused, match="no run to hold it against"):
        asyncio.run(ask.ask("mind", MIND_PATH, a_question()))


# ------------------------------------------------------------------ the plan
def test_the_plan_is_each_scene_at_each_scale_with_everything_the_policy_asks():
    cases = level3.plan(None, "dark")
    declared = settings.get("understand")
    assert [(c.scene, c.scale) for c in cases] == [(s, float(x)) for s in declared["scenes"]
                                                   for x in declared["scales"]]
    assert cases[0].paths == tuple(declared["paths"]) and cases[0].shapes == tuple(declared["shapes"])
    only = level3.plan(["dialog"], "dark", paths=["dw_look"], shapes=["changed"], questions=["look"])[0]
    assert (only.paths, only.shapes, only.questions) == (("dw_look",), ("changed",), ("look",))
    assert level3.describe([only])[0]["paths"] == ["dw_look"]
    with pytest.raises(Refused, match="paths has no gpt"):
        level3.plan(None, "dark", paths=["gpt"])


def test_a_path_answers_only_the_questions_it_is_for_and_every_model_is_the_policys():
    case = level3.plan(None, "dark")[0]
    assert level3.questions_of(case, "dw_look") == ["look"] and level3.questions_of(case, "dw_locate") == ["locate"]
    assert level3.questions_of(case, "claude_observe") == ["look", "locate"]
    from backend.core import paid_prices
    for name in case.paths:
        spec = level3.path(name)
        named = spec.get("model") or (lane.job_spec(spec["job"])["model"] if spec.get("job") else None)
        models = [named] if spec["via"] == "doubleword" else list(spec.get("priced_as", {}).values())
        assert all(paid_prices.price_of("doubleword", model) is not None for model in models)   # each can be held
        if spec["via"] == "claude":
            assert lane.job_spec(spec["job"])["provider"] == "claude"


def test_a_policy_entry_that_cannot_be_asked_is_refused_by_name(monkeypatch):
    real = settings.get
    broken = {"shapes": {"odd": {"region": "screen"}}, "paths": {"odd": {"via": "telepathy"}},
              "questions": {"odd": {"role": "guess", "ask": "?", "max_tokens": 5}}}
    monkeypatch.setattr(settings, "get", lambda *p: broken[p[1]][p[2]] if p[:1] == ("understand",) and len(p) == 3
                        else real(*p))
    for check, said in ((level3.shape, "region"), (level3.path, "via"), (level3.question, "role")):
        with pytest.raises(Refused, match=said):
            check("odd")


# ------------------------------------------------------------------ what a model is shown
def test_a_shape_is_the_region_encoded_no_larger_than_its_limit_with_the_texts_inside_it():
    whole = asyncio.run(level3.shown(picture(), level3.Shape("w", "window", 200, False), 1.0))
    assert whole.box == (0, 0, W, H) and whole.sent == (200, 100) and jpeg_size(whole.jpeg) == (200, 100)
    assert [text for text, _box in whole.texts] == [text for text, _box in TEXTS] and whole.read == ""
    as_captured = asyncio.run(level3.shown(picture(), level3.Shape("w", "window", 0, False), 1.0))
    assert as_captured.sent == (W, H) and as_captured.stages["encode_ms"] >= 0
    from PIL import Image
    red, _green, blue = Image.open(io.BytesIO(as_captured.jpeg)).convert("RGB").getpixel((5, 5))
    assert blue > 150 > red                              # the ring's B, G, R order was put right


def test_the_changed_shape_is_the_changed_region_and_its_texts_are_placed_in_it(monkeypatch):
    changed = asyncio.run(level3.shown(picture(), level3.Shape("c", "changed", 0, False), 1.0))
    x, y, w, h = changed.box
    assert changed.texts == (("Save", (200 - x, 120 - y, 50, 20)),) and changed.sent == (w, h)
    assert asyncio.run(level3.shown(picture(changed=None), level3.Shape("c", "changed", 0, False), 1.0)) is None


def test_a_shape_that_carries_text_has_it_read_on_this_mac_and_the_question_says_it(monkeypatch):
    seen = {}

    async def read(way, level, pixels):
        seen.update(way=way, level=level, shape=pixels.shape)
        return " Save \n", {"total_ms": 7.0}
    monkeypatch.setattr(level2, "read", read)
    view = asyncio.run(level3.shown(picture(), level3.Shape("t", "changed", 0, True), 1.0))
    assert (view.read, view.stages["read_ms"]) == ("Save", 7.0)
    assert (seen["way"], seen["level"]) == ("memory", settings.get("understand", "text_level"))
    sent = level3.asked("look", view, None)
    assert sent.question.startswith(settings.get("understand", "questions", "look")["ask"])
    assert sent.question.endswith(settings.get("understand", "with_text").replace("{text}", "Save"))
    assert sent.jpeg == view.jpeg and sent.role == "look"
    assert sent.max_tokens == settings.get("understand", "questions", "look")["max_tokens"]
    assert sent.instruction == settings.get("understand", "instruction").strip()


def test_a_region_is_sent_once_at_each_size_however_many_shapes_name_it(monkeypatch):
    shapes = {"big": level3.Shape("big", "window", 1536, False), "mid": level3.Shape("mid", "window", 1024, False),
              "small": level3.Shape("small", "window", 200, False),
              "changed": level3.Shape("changed", "changed", 0, False)}
    monkeypatch.setattr(level3, "shape", lambda name: shapes[name])
    views = asyncio.run(level3.all_shown([picture(0, changed=None), picture(1)], list(shapes), 1.0))
    assert [(v.step, v.shape.name) for v in views] == [(0, "big"), (0, "small"), (1, "big"), (1, "small"),
                                                       (1, "changed")]


def test_the_text_to_locate_is_one_that_appears_once_chosen_by_the_seed():
    view = asyncio.run(level3.shown(picture(), level3.Shape("w", "window", 0, False), 1.0))
    first = level3.goal(view, 7)
    assert first in view.texts and level3.goal(view, 7) == first
    assert {level3.goal(view, seed) for seed in range(40)} == set(view.texts)       # every text can be asked for
    twice = level3.Shown(view.shape, 1, "s", view.box, view.jpeg, view.sent,
                         (("OK", (1, 1, 5, 5)), ("OK", (9, 9, 5, 5))), "", {})
    assert level3.goal(twice, 7) is None
    asked = level3.asked("locate", view, first)
    assert f'"{first[0]}"' in asked.question and asked.role == "locate" and "{text}" not in asked.question


# ------------------------------------------------------------------ the judgement
def view_of(sent=(200, 100)):
    return level3.Shown(level3.Shape("w", "window", 200, False), 1, "s", (0, 0, W, H), b"", sent, TEXTS, "", {})


@pytest.mark.parametrize("said, grid, expected", [
    ('{"x": 562, "y": 650}', 1000, (1, 1, 0.0)),                      # the centre of "Save", on a 0..1000 grid
    ('```json\n{"x": 112, "y": 65}\n```', None, (1, 1, 1.0)),         # in pixels of the 200 x 100 picture sent
    ('{"point_2d": [225, 650]}', 1000, (1, 1, 0.0)),                  # (asked for "Cancel" below)
    ('{"x": 100, "y": 200}', 1000, (1, 0, None)),                     # somewhere else
])
def test_a_position_is_judged_against_the_texts_box_whatever_grid_it_is_on(said, grid, expected):
    wanted = TEXTS[1] if "point_2d" in said else TEXTS[2]
    found = level3.judge_locate(view_of(), wanted, ask.Answer(text=said), grid, per_pt=2.0)
    located, inside, distance = expected
    assert (found["located"], found["inside"]) == (located, inside)
    if distance is not None:
        assert found["distance_px"] <= distance + 1.0 and found["distance_pt"] == round(found["distance_px"] / 2.0, 1)
    else:
        assert found["distance_px"] > 50


def test_an_answer_with_no_position_in_it_is_not_located_and_a_failed_ask_is_not_judged():
    assert level3.judge_locate(view_of(), TEXTS[2], ask.Answer(text="It is near the bottom."), 1000, 1.0) == {
        "located": 0}
    assert level3.judged("look", view_of(), None, ask.Answer(outcome="rate_limited"), {}, 1.0) == {}


def test_a_look_is_judged_by_the_scenes_own_words_and_a_locate_uses_the_paths_grid_unless_the_answer_says():
    look = level3.judged("look", view_of(), None, ask.Answer(text="Save changes to report.txt? Cancel Save"), {}, 1.0)
    assert (look["word_recall"], look["word_precision"]) == (1.0, 1.0)
    by_path = level3.judged("locate", view_of(), TEXTS[2], ask.Answer(text='{"x": 562, "y": 650}'), {"grid": 1000}, 1.0)
    by_answer = level3.judged("locate", view_of(), TEXTS[2], ask.Answer(text='{"x": 5620, "y": 6500}', grid=10000),
                              {"grid": 1000}, 1.0)
    assert by_path["inside"] == 1 and by_answer["inside"] == 1


# ------------------------------------------------------------------ a run
@pytest.fixture
def staged(monkeypatch, tmp_path):
    """A run with the capture and the providers stood in: what is asked, in what order."""
    state = SimpleNamespace(asked=[], captured=[], alone=[], reachable="", capped_after=None)

    async def capture(case, seed, target, most=None):
        state.captured.append((case.scene, case.scale, target, most))
        return [picture(0, changed=None), picture(1)], {"per_pt": case.scale, "ring_pixels": [W, H], "steps": 2}

    async def answer(name, spec, asked):
        if state.capped_after is not None and len(state.asked) >= state.capped_after:
            raise budget.Capped("its cap is $1.50")
        state.asked.append((name, asked.role, task_budget.current().scope))
        said = '{"x": 500, "y": 500}' if asked.role == "locate" else "Save"
        return ask.Answer(text=said, model="m", usd=0.001, stages={"ttft_ms": 300.0, "total_ms": 900.0}, finish="stop",
                          usage={"input": 900, "output": 5, "cache_read": 0, "cache_write": 0})

    async def reachable():
        return state.reachable
    monkeypatch.setattr(level2, "_capture", capture)
    async def close():
        state.closed = getattr(state, "closed", 0) + 1
    monkeypatch.setattr(ask, "ask", answer)
    monkeypatch.setattr(ask, "mind_reachable", reachable)
    monkeypatch.setattr(ask, "close", close)
    monkeypatch.setattr(level3.guards, "check_ready", lambda reader: state.alone.append(len(state.asked)))
    from backend.core import env_bootstrap
    monkeypatch.setattr(env_bootstrap, "load_env_once", lambda: True)
    state.run = rows.Run.open(level=3, condition="quiet", commit="", into=tmp_path)
    return state


def test_a_run_never_looks_at_anything_but_the_test_window(staged):
    with pytest.raises(Refused, match="only the test window's"):
        asyncio.run(level3.run_cases(staged.run, level3.plan(None, "dark"), seed=1, target="display", os_reader=None))
    assert staged.captured == [] and staged.asked == []


def test_a_stream_that_is_not_the_test_windows_size_is_refused_before_anything_is_asked(staged, monkeypatch):
    async def capture(case, seed, target, most=None):
        return [picture(1)], {"per_pt": 1.5, "ring_pixels": [1440, 900], "steps": 1}
    monkeypatch.setattr(level2, "_capture", capture)
    with pytest.raises(Refused, match="not the test window's"):
        asyncio.run(level3.run_cases(staged.run, level3.plan(None, "dark"), seed=1, target="window", os_reader=None))
    assert staged.asked == []


def test_every_scene_is_captured_first_then_each_path_is_asked_inside_the_runs_frame(staged):
    cases = level3.plan(["dialog"], "dark", paths=["dw_look", "claude_observe"], shapes=["window_768", "changed"])
    asyncio.run(level3.run_cases(staged.run, cases, seed=1, target="window", os_reader=None))
    pictures_asked = int(settings.number("understand", "pictures"))
    assert staged.captured == [("dialog", 1.0, "window", pictures_asked), ("dialog", 2.0, "window", pictures_asked)]
    repeats = int(settings.number("understand", "repeats"))
    paths = [name for name, _role, _scope in staged.asked]
    ladder = sum(int(n) for n in settings.numbers("understand", "load", "in_flight"))
    views = 3 * 2                        # per scale: the window twice (two steps) and one changed region
    assert paths.count("dw_look") == views * repeats + ladder and paths.count("claude_observe") == views * 2 * repeats
    assert paths.index("claude_observe") > max(i for i, p in enumerate(paths[:-ladder]) if p == "dw_look")
    # The run asks whether it may still run before each capture, before each path, and before the load.
    assert staged.alone == [0, 0, 0, views * repeats, views * repeats + views * 2 * repeats]
    assert {scope for _name, _role, scope in staged.asked} == {budget.RUN_PROFILE}
    found = [row for row in rows.load(staged.run.path) if row.get("what") == "understand"]
    row = next(r for r in found if r["case"]["path"] == "claude_observe" and r["case"]["question"] == "locate")
    assert row["provider_path"] == "claude" and row["cost_usd"] == 0.001 and row["cache_state"] == "cold"
    assert row["metrics"]["ttft_ms"] == 300.0 and row["metrics"]["tokens_input"] == 900 and "located" in row["metrics"]
    assert row["sizes"]["sent"] and row["case"]["in_flight"] == 1 and row["model"] == "m"
    assert (row["finish"], row["metrics"]["cut_short"]) == ("stop", 0)
    assert sorted({r["case"]["in_flight"] for r in found}) == [1, 2, 4, 8]
    assert not any("Save" in json.dumps(r) for r in found)                # what a model said is judged, never kept


def test_a_mind_that_is_not_there_is_one_row_and_its_path_is_skipped(staged):
    staged.reachable = "the Mind did not answer at http://127.0.0.1:8000/v1: ClientConnectorError"
    cases = level3.plan(["dialog"], "dark", paths=["mind"], shapes=["changed"])
    asyncio.run(level3.run_cases(staged.run, cases, seed=1, target="window", os_reader=None))
    found = [row for row in rows.load(staged.run.path) if row.get("what") == "understand"]
    assert staged.asked == [] and [(r["outcome"], r["provider_path"]) for r in found] == [("unreachable", "mind")]


def test_a_path_that_cannot_be_asked_at_all_is_asked_once_and_left_and_never_loaded(staged, monkeypatch):
    async def answer(name, spec, asked):
        staged.asked.append((name, asked.role, ""))
        return ask.Answer(outcome="auth" if name == "dw_look" else "ok", text="Save", detail="HTTP 401")
    monkeypatch.setattr(ask, "ask", answer)
    cases = level3.plan(["dialog"], "dark", paths=["dw_look", "claude_observe"], shapes=["changed"], questions=["look"])
    asyncio.run(level3.run_cases(staged.run, cases, seed=1, target="window", os_reader=None))
    paths = [name for name, _role, _scope in staged.asked]
    assert paths.count("dw_look") == 1
    assert paths.count("claude_observe") == 2 * int(settings.number("understand", "repeats"))
    found = [row for row in rows.load(staged.run.path) if row.get("what") == "understand"]
    assert [(r["outcome"], r["why"]) for r in found if r["case"]["path"] == "dw_look"] == [("auth", "HTTP 401")]
    assert {r["case"]["in_flight"] for r in found} == {1} and staged.closed == 1       # no load on a path that is down
    assert set(ask.UNUSABLE) >= {"lane_off", "auth", "economic", "unpriced", "not_configured"}


def test_requests_in_flight_that_fit_are_recorded_before_the_run_ends_capped(staged):
    cases = level3.plan(["dialog"], "dark", paths=["dw_look"], shapes=["changed"], questions=["look"])
    repeats = int(settings.number("understand", "repeats"))
    staged.capped_after = 2 * repeats + 1 + 2 + 2         # every plain ask, the ladder's 1 and 2, and 2 of its 4
    with pytest.raises(budget.Capped):
        asyncio.run(level3.run_cases(staged.run, cases, seed=1, target="window", os_reader=None))
    found = [row for row in rows.load(staged.run.path) if row.get("what") == "understand"]
    assert [r["case"]["in_flight"] for r in found if r["case"]["in_flight"] > 1] == [2, 2, 4, 4]
    assert staged.closed == 1                            # the providers' connections are closed however it ends


# ------------------------------------------------------------------ the command
def test_level3_is_a_command_with_no_way_to_ask_for_the_whole_display(capsys):
    args = cli._arguments(["level3", "--condition", "quiet", "--path", "dw_look", "--shape", "changed"])
    assert cli.LEVELS["level3"] == (3, level3) and cli._cases(args, "dark")[0].paths == ("dw_look",)
    with pytest.raises(SystemExit):
        cli._arguments(["level3", "--condition", "quiet", "--allow-full-display"])
    assert 3 not in settings.whole_numbers("full_display", "levels")


def test_a_run_that_meets_its_cap_ends_capped_and_says_so(monkeypatch, tmp_path, capsys):
    async def run_cases(run, cases, **kw):
        run.sample("understand", outcome="ok", cost_usd=1.49)
        raise budget.Capped("sight_bench_run r1: its cap is $1.50")
    monkeypatch.setattr(level3, "run_cases", run_cases)
    monkeypatch.setattr(cli, "_plan", lambda args: (None, "window", [], 1))
    monkeypatch.setattr(cli, "_own_state", lambda: None)
    monkeypatch.setattr(cli, "_header", lambda *a: {})
    monkeypatch.setattr(cli.observe, "start", lambda: "off")
    monkeypatch.setattr(cli.observe, "stop", lambda: None)
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    assert cli.main(["level3", "--condition", "quiet"]) == cli.EXIT_CAPPED
    (path,) = tmp_path.glob("*.jsonl")
    end = rows.load(path)[-1]
    assert (end["kind"], end["outcome"]) == ("end", "capped") and "$1.50" in end["why"]
