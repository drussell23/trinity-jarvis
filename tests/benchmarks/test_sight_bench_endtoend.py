"""The sight benchmark's end-to-end run: one look at a time of the newest frame the production
pipeline hands over, read here and put to a cascade of paths; then, per step of the scene,
whether it was understood and how far behind the screen the model was.

Nothing here reaches a provider, captures a screen or opens a window: the pipeline, the
window, the reading and the asking are stand-ins that say what they were given.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import numpy as np
import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import ask, budget, endtoend, level2, level3, rows, settings, testwindow
from scripts.benchmarks.sight.settings import Refused

TEXTS = ("Waiting for the build", "Build step 1 of 2: token 4411", "Build step 2 of 2: token 9020")
MS = 1_000_000


def frame(step=0, scale=1.0):
    """A frame the size of the test window whose first pixel says which step it shows."""
    layout = testwindow.layout()
    pixels = np.zeros((int(layout.height_pt * scale), int(layout.width_pt * scale), 3), dtype=np.uint8)
    pixels[0, 0, 0] = step
    return pixels


def step(index, t_ns):
    return {"drawn": index, "t_ns": t_ns, "label": f"step {index}",
            "boxes": [{"text": TEXTS[index], "x": 10, "y": 10, "w": 200, "h": 20}]}


def case(cascade=("dw_look", "claude_observe"), shape="window_1536"):
    return endtoend.Case("burst", "dark", {"seconds": 1}, tuple(cascade), shape, "look")


def an_answer(outcome="ok", text="", usd=0.001):
    return ask.Answer(outcome=outcome, text=text, model="m", usd=usd, finish="stop",
                      stages={"held_ms": 5.0, "ttft_ms": 300.0, "total_ms": 900.0},
                      usage={"input": 800, "output": 9, "cache_read": 0, "cache_write": 0})


@pytest.fixture
def stood_in(monkeypatch, tmp_path):
    """The reading and the asking stood in: a frame reads as its step's text, and a path
    answers with it (or as the test says)."""
    state = SimpleNamespace(asked=[], outcomes={}, read=[], gate=None, first_ask=asyncio.Event(), closed=0,
                            scopes=[], read_takes=0.0)

    async def read(way, level, pixels):
        await asyncio.sleep(state.read_takes)
        state.read.append((way, level))
        return TEXTS[int(pixels[0, 0, 0])], {"total_ms": 40.0}

    async def answer(name, spec, asked):
        from backend.core import task_budget
        frame_now = task_budget.current()
        state.scopes.append(frame_now.scope if frame_now is not None else None)
        state.asked.append((name, asked))
        state.first_ask.set()
        said = state.outcomes.get(name, "ok")
        if isinstance(said, BaseException):
            raise said
        if state.gate is not None:
            await state.gate.wait()
        return an_answer(said, asked.question if said == "ok" else "")

    async def unreachable():
        return ""

    async def close():
        state.closed += 1
    monkeypatch.setattr(level2, "read", read)
    monkeypatch.setattr(ask, "ask", answer)
    monkeypatch.setattr(ask, "mind_reachable", unreachable)
    monkeypatch.setattr(ask, "close", close)
    state.run = rows.Run.open(level=4, condition="quiet", commit="", into=tmp_path)
    return state


def samples(run, what):
    return [row for row in rows.of_kind(rows.load(run.path), "sample") if row["what"] == what]


# ------------------------------------------------------------------ the plan
def test_the_plan_is_each_scene_with_the_policys_cascade_in_its_order_unless_one_is_named():
    cases = endtoend.plan(None, "dark")
    assert [c.scene for c in cases] == list(settings.names("end_to_end", "scenes"))
    assert cases[0].cascade == settings.names("end_to_end", "cascade") and len(cases[0].cascade) >= 2
    assert level3.shape(cases[0].shape).region == "window"
    named = endtoend.plan(["burst"], "dark", ["claude_observe", "dw_look"])
    assert [c.scene for c in named] == ["burst"] and named[0].cascade == ("claude_observe", "dw_look")
    assert named[0].named()["cascade"] == "claude_observe>dw_look"


def test_a_plan_the_pipeline_cannot_serve_is_refused_before_anything_starts(monkeypatch):
    with pytest.raises(Refused, match="dw_locate does not answer"):
        endtoend.plan(None, "dark", ["dw_locate"])
    with pytest.raises(Refused, match="paths"):
        endtoend.plan(None, "dark", ["telepathy"])
    real = settings.get
    monkeypatch.setattr(settings, "get", lambda *p: "changed" if p == ("end_to_end", "shape") else real(*p))
    with pytest.raises(Refused, match="whole-window shape"):
        endtoend.plan(None, "dark")


# ------------------------------------------------------------------ the newest frame
def test_only_the_newest_frame_is_ever_looked_at_and_idle_means_nothing_waits():
    async def go():
        newest = endtoend.Newest()
        newest.take(frame(0))
        newest.take(frame(1))
        newest.take(frame(2))
        index, handed_ns, got = await newest.next()
        assert (index, int(got[0, 0, 0]), handed_ns) == (2, 2, newest.handed_ns[-1]) and not newest.idle.is_set()
        waiting = asyncio.ensure_future(newest.next())
        await asyncio.sleep(0)
        assert newest.idle.is_set() and not waiting.done()
        newest.take(frame(1))
        assert not newest.idle.is_set() and (await waiting)[0] == 3
        newest.take(frame(2))
        newest.forget()                                  # (the window before its scene began)
        assert not newest.arrived.is_set() and len(newest.handed_ns) == 5
    asyncio.run(go())


@pytest.mark.parametrize("width, height, per_pt", [(960, 600, 1.0), (1920, 1200, 2.0), (962, 601, 962 / 960)])
def test_a_frame_the_size_of_the_test_window_is_its_own(width, height, per_pt):
    assert endtoend.own_window(np.zeros((height, width, 3), dtype=np.uint8)) == pytest.approx(per_pt)


@pytest.mark.parametrize("width, height", [(1440, 900), (2880, 1800), (960, 900), (1280, 600)])
def test_a_frame_of_any_other_size_is_never_sent(width, height):
    with pytest.raises(Refused, match="only the test window's pictures are ever sent"):
        endtoend.own_window(np.zeros((height, width, 3), dtype=np.uint8))


# ------------------------------------------------------------------ one look
def test_a_look_reads_the_frame_as_handed_and_asks_the_first_path_of_the_cascade(stood_in):
    look = endtoend.Look(0, 1, 2)
    asyncio.run(endtoend.look_at(case(), frame(1), look, set()))
    (name, asked), = stood_in.asked
    assert name == "dw_look" and asked.role == "look" and asked.jpeg[:2] == b"\xff\xd8"
    assert stood_in.read == [("handed", settings.get("end_to_end", "read_level"))] and look.read == TEXTS[1]
    assert look.understood and look.read_ns and look.read_ns <= look.done_ns and look.answered_ns <= look.done_ns
    assert look.sizes["pixels"] == [960, 600] and look.sizes["sent"] == [960, 600] and look.sizes["encoded_bytes"]
    assert {"read_ms", "encode_ms"} <= set(look.stages)
    assert TEXTS[1] not in asked.question                # the picture alone: the shape carries no text


def test_the_next_path_is_asked_only_when_the_one_before_did_not_answer(stood_in):
    stood_in.outcomes["dw_look"] = "rate_limited"
    look, dead = endtoend.Look(0, 1, 2), set()
    asyncio.run(endtoend.look_at(case(), frame(1), look, dead))
    assert [(name, answer.outcome) for name, answer in look.tried] == [("dw_look", "rate_limited"),
                                                                       ("claude_observe", "ok")]
    assert look.understood and dead == set()             # a refusal for now: asked again at the next look


def test_a_path_that_cannot_be_asked_at_all_is_left_for_the_rest_of_the_run(stood_in):
    stood_in.outcomes["dw_look"] = ask.UNUSABLE[0]
    dead = set()
    for n in range(2):
        asyncio.run(endtoend.look_at(case(), frame(n), endtoend.Look(n, 1, 2), dead))
    assert [name for name, _asked in stood_in.asked] == ["dw_look", "claude_observe", "claude_observe"]
    assert dead == {"dw_look"}


def test_no_path_left_is_a_look_that_was_read_and_not_understood(stood_in):
    look = endtoend.Look(0, 1, 2)
    asyncio.run(endtoend.look_at(case(), frame(2), look, {"dw_look", "claude_observe"}))
    assert not look.tried and not look.understood and look.read == TEXTS[2] and look.done_ns


def test_a_shape_that_carries_the_text_is_read_first_and_the_question_says_it(stood_in, monkeypatch):
    real = level3.shape
    monkeypatch.setattr(level3, "shape", lambda name: level3.Shape(name, "window", 0, True) if name == "with_words"
                        else real(name))
    look = endtoend.Look(0, 1, 2)
    stood_in.read_takes = 0.3                            # longer than encoding the picture: the ask must wait for it
    asyncio.run(endtoend.look_at(case(shape="with_words"), frame(1), look, set()))
    assert TEXTS[1] in stood_in.asked[0][1].question and look.read_ns <= look.answered_ns


def test_a_frame_that_is_not_the_windows_ends_the_looking_before_anything_is_read_or_asked(stood_in):
    async def go():
        newest, looks = endtoend.Newest(), []
        newest.take(np.zeros((900, 1440, 3), dtype=np.uint8))
        with pytest.raises(Refused, match="not the test window's"):
            await endtoend.looking(case(), newest, looks, set())
        return looks
    assert asyncio.run(go()) == [] and stood_in.asked == [] and stood_in.read == []


# ------------------------------------------------------------------ which step a frame shows
def test_a_frame_shows_the_step_its_words_are_closest_to_among_those_drawn_by_then():
    drawn = [step(0, 100), step(1, 200), step(2, 300)]
    assert endtoend.shows(TEXTS[1], drawn, 250) == 1
    assert endtoend.shows(TEXTS[0], drawn, 205) == 0     # captured just after step 1 was drawn, still showing step 0
    assert endtoend.shows(TEXTS[2], drawn, 250) == 1     # a step not drawn yet is never the answer
    assert endtoend.shows("", drawn, 350) == 2           # nothing read: the last one drawn
    assert endtoend.shows(TEXTS[0], drawn, 50) == -1     # before the scene's first step


def looked(index, step_shown, captured, answered=0, read_ns=0, outcome="ok", text=None):
    look = endtoend.Look(index, captured + 1 * MS, captured + 2 * MS, read=TEXTS[step_shown], read_ns=read_ns)
    look.tried = [("dw_look", an_answer(outcome, TEXTS[step_shown] if text is None else text))]
    look.answered_ns, look.done_ns = answered, answered or captured + 3 * MS
    return look


def test_looks_are_placed_by_the_gates_record_of_when_their_frame_was_captured():
    drawn = [step(0, 100 * MS), step(1, 200 * MS)]
    one, lost = looked(0, 1, 0), looked(5, 0, 0)
    found = endtoend.Played(drawn, [(210 * MS, 215 * MS)], [one, lost], 900 * MS)
    endtoend.placed(found)
    assert (one.capture_ns, one.step) == (210 * MS, 1)
    assert lost.capture_ns == 0 and lost.seen_ns == lost.handed_ns and lost.step == -1   # no record: when handed


# ------------------------------------------------------------------ per step, and freshness
def test_a_step_is_understood_superseded_or_never_looked_at():
    first = looked(0, 0, 110 * MS, answered=900 * MS, read_ns=160 * MS)
    last = looked(1, 2, 910 * MS, answered=1700 * MS, read_ns=950 * MS)
    failed = looked(2, 2, 1710 * MS, read_ns=1750 * MS, outcome="timeout")
    for look, shown in ((first, 0), (last, 2), (failed, 2)):
        look.step = shown
    looks = [first, last, failed]
    assert endtoend.step_outcome(0, looks) == ("ok", first, first)
    assert endtoend.step_outcome(1, looks) == ("superseded", None, None)
    assert endtoend.step_outcome(2, looks) == ("ok", last, last)
    assert endtoend.step_outcome(2, [failed]) == ("not_understood", failed, None)
    assert endtoend.step_outcome(1, [first]) == ("never_looked_at", None, None)
    assert endtoend.step_outcome(0, [failed])[0] == "never_looked_at"    # a later look that understood nothing


def test_freshness_is_the_age_of_the_newest_understood_frame_and_how_long_the_screen_has_been_ahead():
    drawn = [step(0, 0), step(1, 1000 * MS), step(2, 1100 * MS)]
    first = looked(0, 0, 20 * MS, answered=900 * MS)
    last = looked(1, 2, 1150 * MS, answered=2500 * MS)
    first.capture_ns, first.step, last.capture_ns, last.step = 20 * MS, 0, 1150 * MS, 2
    looks = [first, last]
    assert endtoend.fresh_at(drawn, looks, 500 * MS) == {"outcome": "blind", "steps_behind": 1, "behind_ms": 500.0}
    assert endtoend.fresh_at(drawn, looks, 950 * MS) == {"outcome": "fresh", "steps_behind": 0, "behind_ms": 0.0,
                                                         "age_ms": 930.0}
    assert endtoend.fresh_at(drawn, looks, 2000 * MS) == {"outcome": "behind", "steps_behind": 2, "behind_ms": 1000.0,
                                                          "age_ms": 1980.0}
    assert endtoend.fresh_at(drawn, looks, 2600 * MS)["outcome"] == "fresh"
    said = endtoend.freshness(drawn, looks, 2600 * MS, 1.0)
    assert [(s["at_s"], s["outcome"]) for s in said] == [(0.0, "blind"), (1.0, "behind"), (2.0, "behind")]
    assert endtoend.freshness([], looks, 5, 1.0) == [] and endtoend.freshness(drawn, looks, 5, 0) == []


def test_a_case_is_recorded_per_step_per_look_and_per_second(stood_in):
    drawn = [step(0, 0), step(1, 1000 * MS), step(2, 1100 * MS)]
    first = looked(0, 0, 20 * MS, answered=900 * MS, read_ns=70 * MS)
    last = looked(1, 2, 1150 * MS, answered=2500 * MS, read_ns=1200 * MS, text=TEXTS[2] + " extra")
    handed = [(20 * MS, 22 * MS), (1150 * MS, 1152 * MS), (1160 * MS, 1161 * MS)]
    endtoend.record(stood_in.run, case(), endtoend.Played(drawn, handed, [first, last], 2600 * MS))
    understood = samples(stood_in.run, "understood")
    assert [(row["step"], row["outcome"]) for row in understood] == [(0, "ok"), (1, "superseded"), (2, "ok")]
    assert understood[0]["metrics"] == {"read_ms": 70.0, "read_recall": 1.0, "understand_ms": 900.0,
                                        "first_token_ms": 300.0, "words_expected": 4, "words_read": 4,
                                        "word_recall": 1.0, "word_precision": 1.0}
    assert understood[1]["metrics"] == {} and understood[2]["metrics"]["word_precision"] < 1.0
    assert understood[2]["metrics"]["understand_ms"] == 1400.0
    looks = samples(stood_in.run, "look")
    assert [(row["step"], row["outcome"], row["case"]["answered_by"]) for row in looks] == [(0, "ok", "dw_look"),
                                                                                             (2, "ok", "dw_look")]
    assert looks[0]["provider_path"] == "doubleword" and looks[0]["cost_usd"] == pytest.approx(0.001)
    assert looks[0]["tried"] == ["dw_look:ok"] and looks[0]["metrics"]["frame_age_ms"] == 2.0
    assert looks[0]["metrics"]["tokens_input"] == 800 and looks[0]["metrics"]["cut_short"] == 0
    assert [row["outcome"] for row in samples(stood_in.run, "noticed")] == ["ok", "ok", "ok"]
    assert [row["outcome"] for row in samples(stood_in.run, "freshness")] == ["blind", "behind", "behind"]
    (whole,) = samples(stood_in.run, "end_to_end")
    assert whole["outcome"] == "ok" and whole["metrics"] == {
        "steps": 3, "steps_understood": 2, "handed": 3, "looks": 2, "looks_understood": 2, "behind_ms_max": 1000.0,
        "look_ms_median": 1113.0, "final_change_understood": 1, "final_change_lag_ms": 1400.0}


def test_keeping_up_says_one_looks_time_and_the_last_changes_lag_or_that_it_was_never_understood():
    drawn = [step(0, 0), step(1, 1000 * MS), step(2, 1100 * MS)]
    one = looked(0, 0, 20 * MS, answered=900 * MS)
    one.step = 0
    assert endtoend.keeping_up(drawn, [one]) == {"final_change_understood": 0, "look_ms_median": 878.0}
    late, later = looked(1, 2, 1150 * MS, answered=2500 * MS), looked(2, 2, 1200 * MS, answered=2300 * MS)
    late.step, later.step = 2, 2
    said = endtoend.keeping_up(drawn, [one, late, later])
    assert said["look_ms_median"] == 1098.0 and said["final_change_lag_ms"] == 1200.0     # the first to hear it
    unanswered = looked(1, 2, 1150 * MS, outcome="timeout")
    unanswered.step = 2
    assert endtoend.keeping_up(drawn, [unanswered]) == {"final_change_understood": 0}
    assert endtoend.keeping_up([], []) == {"final_change_understood": 0}


def test_rows_say_how_long_after_the_glass_a_frame_was_read_and_understood(stood_in):
    drawn = [step(0, 0), step(1, 1000 * MS)]
    first = looked(0, 0, 20 * MS, answered=900 * MS, read_ns=70 * MS)
    unsaid = looked(1, 1, 1150 * MS, answered=2500 * MS, read_ns=1200 * MS)
    handed = [(20 * MS, 22 * MS), (1150 * MS, 1152 * MS)]
    found = endtoend.Played(drawn, handed, [first, unsaid], 2600 * MS, shown={20 * MS: 28 * MS})
    endtoend.record(stood_in.run, case(), found)
    assert (first.display_ns, unsaid.display_ns) == (28 * MS, 0)
    timed, untimed = samples(stood_in.run, "understood")
    assert timed["metrics"]["glass_to_read_ns"] == 42 * MS and timed["metrics"]["glass_to_understand_ns"] == 872 * MS
    assert not any(key.startswith("glass_to_") for key in untimed["metrics"])    # its source did not say
    looks = samples(stood_in.run, "look")
    assert looks[0]["metrics"]["compositor_lead_ns"] == -8 * MS and "compositor_lead_ns" not in looks[1]["metrics"]
    noticed = samples(stood_in.run, "noticed")
    assert noticed[0]["metrics"]["glass_to_notice_ns"] == 0 and noticed[0]["metrics"]["compositor_lead_ns"] == -8 * MS
    assert "glass_to_notice_ns" not in noticed[1]["metrics"]


def test_the_runs_first_look_is_cold_and_its_rows_are_summed_apart(stood_in):
    drawn = [step(0, 0), step(1, 1000 * MS)]
    first = looked(0, 0, 20 * MS, answered=3000 * MS, read_ns=1900 * MS)
    second = looked(1, 1, 3010 * MS, answered=3900 * MS, read_ns=3100 * MS)
    found = endtoend.Played(drawn, [(20 * MS, 22 * MS), (3010 * MS, 3012 * MS)], [first, second], 4000 * MS, cold=True)
    endtoend.record(stood_in.run, case(), found)
    assert [row["case"].get("cold") for row in samples(stood_in.run, "look")] == [1, None]
    assert [row["case"].get("cold") for row in samples(stood_in.run, "understood")] == [1, None]
    assert all("cold" not in row["case"] for what in ("noticed", "freshness", "end_to_end")
               for row in samples(stood_in.run, what))


def test_a_look_that_was_cut_off_or_never_answered_says_so(stood_in):
    unfinished = endtoend.Look(0, 30 * MS, 31 * MS)
    refused = looked(1, 0, 40 * MS, outcome="rate_limited")
    refused.tried.insert(0, ("mind", an_answer("timeout", usd=None)))
    refused.tried.insert(1, ("claude_hands", an_answer("timeout", usd=0.002)))    # an attempt that cost and failed
    endtoend.record(stood_in.run, case(), endtoend.Played([step(0, 0)], [], [unfinished, refused], 100 * MS,
                                                          failed=budget.Capped("its cap is $1.50")))
    cut, failed = samples(stood_in.run, "look")
    assert cut["outcome"] == "unfinished" and cut["provider_path"] == "" and cut["cost_usd"] == 0
    assert failed["outcome"] == "rate_limited" and failed["case"]["answered_by"] == ""
    assert failed["tried"] == ["mind:timeout", "claude_hands:timeout", "dw_look:rate_limited"]
    assert failed["metrics"]["paths_tried"] == 3 and failed["cost_usd"] == pytest.approx(0.003)
    assert samples(stood_in.run, "understood")[0]["outcome"] == "not_understood"
    assert samples(stood_in.run, "end_to_end")[0]["outcome"] == "cut"


# ------------------------------------------------------------------ a scene in front of the pipeline
class Pipeline:
    """A pipeline that hands over what the test tells it to, through the gate's three calls
    the probe times (a take's record is where a frame's capture time comes from)."""
    targeted, failure, _capture_task = True, None, None

    def __init__(self):
        self.subscribers, self.started, self.stopped = [], 0, 0
        self.reader = SimpleNamespace(last_info={}, read_latest=lambda *a, **k: None)

    def _ring_changed(self, reader):
        return True

    def _should_process(self, taken):
        return True

    def _take_frame(self, reader):
        return self._next, True

    def subscribe(self, callback):
        self.subscribers.append(callback)

    async def start(self):
        self.started += 1
        asyncio.get_running_loop().call_soon(self.hand, frame(0))    # the window before its scene

    async def stop(self):
        self.stopped += 1

    def hand(self, pixels):
        self.reader.last_info = {"capture_ns": time.monotonic_ns()}
        self._next = SimpleNamespace(data=pixels)
        taken, _keep = self._take_frame(self.reader)
        for callback in self.subscribers:
            callback(taken.data, 0, 0.0)


class Window:
    """A scene of three steps: the second and third are drawn while the first is being asked about."""

    def __init__(self, pipeline, state, frames=None, stays=False):
        self.pipeline, self.state, self.drawn, self.stays = pipeline, state, [], stays
        self.frames = frames or [frame(0), frame(1), frame(2)]

    def draw(self, index):
        self.drawn.append(step(index, time.monotonic_ns()))
        self.pipeline.hand(self.frames[index])

    async def play(self):
        self.draw(0)
        if self.stays:
            await asyncio.Event().wait()
        await self.state.first_ask.wait()
        self.draw(1)
        self.draw(2)
        self.state.gate.set()
        return self.drawn


def watched(state, window=None, pipeline=None):
    async def go():
        state.gate = asyncio.Event()
        stage = pipeline or Pipeline()
        with budget.run_scope("r1"):
            found = await endtoend._watched(case(), window or Window(stage, state), stage, set())
        return found, stage
    return asyncio.run(go())


def test_a_change_that_arrives_while_a_look_is_in_flight_is_replaced_by_the_next_and_never_queued(stood_in):
    found, pipeline = watched(stood_in)
    assert (pipeline.started, pipeline.stopped, found.failed) == (1, 1, None)
    assert len(found.handed) == 4 and len(found.drawn) == 3      # the window before its scene, then three steps
    assert [look.index for look in found.looks] == [1, 3]        # the frame before the scene is never looked at
    endtoend.placed(found)
    assert [look.step for look in found.looks] == [0, 2] and all(look.understood for look in found.looks)
    assert [look.capture_ns for look in found.looks] == [found.handed[1][0], found.handed[3][0]]
    assert [endtoend.step_outcome(n, found.looks)[0] for n in range(3)] == ["ok", "superseded", "ok"]
    assert found.until_ns >= found.looks[-1].done_ns             # the last look was waited for, not cut off
    assert stood_in.scopes == [budget.RUN_PROFILE] * 2           # each look's call is held against the run's cap


def test_a_cap_met_while_looking_cuts_the_scene_short_and_keeps_what_was_seen(stood_in):
    stood_in.outcomes["dw_look"] = budget.Capped("sight_bench_run r1: its cap is $1.50")
    pipeline = Pipeline()
    found, _ = watched(stood_in, Window(pipeline, stood_in, stays=True), pipeline)
    assert isinstance(found.failed, budget.Capped) and pipeline.stopped == 1
    assert len(found.drawn) == 1 and len(found.looks) == 1 and not found.looks[0].done_ns


def test_a_pipeline_that_hands_over_anything_but_the_window_ends_the_run_with_nothing_sent(stood_in):
    pipeline = Pipeline()
    window = Window(pipeline, stood_in, frames=[np.zeros((900, 1440, 3), dtype=np.uint8)], stays=True)
    found, _ = watched(stood_in, window, pipeline)
    assert isinstance(found.failed, Refused) and found.looks == [] and stood_in.asked == [] and stood_in.read == []


def test_a_pipeline_that_is_not_a_stream_of_the_window_alone_is_refused_before_it_starts(stood_in, monkeypatch):
    from backend.vision.realtime import frame_pipeline
    made = []

    class Untargeted:
        targeted = False

        def __init__(self, **how):
            made.append(how)

    class Opened:
        ready = {"window_id": 41}

        def __init__(self, steps, **how):
            self.steps = steps

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False
    monkeypatch.setattr(frame_pipeline, "FramePipeline", Untargeted)
    monkeypatch.setattr(testwindow, "TestWindow", Opened)
    with pytest.raises(Refused, match="not a stream of the test window alone"):
        asyncio.run(endtoend.played(stood_in.run, endtoend.plan(["burst"], "dark")[0], 1))
    assert made == [{"use_sck": True, "motion_detect": True, "window_id": 41,
                     "granted_apps": testwindow.granted()}] and stood_in.asked == []


# ------------------------------------------------------------------ a run
def test_a_run_never_looks_at_anything_but_the_test_window(stood_in):
    with pytest.raises(Refused, match="only the test window's"):
        asyncio.run(endtoend.run_cases(stood_in.run, [case()], seed=1, target="display", os_reader=None))
    assert stood_in.asked == [] and stood_in.closed == 0


def test_what_a_scene_showed_is_recorded_inside_the_runs_frame_before_a_cap_ends_the_run(stood_in, monkeypatch):
    from backend.core import env_bootstrap, task_budget
    scopes, alone = [], []

    async def played(run, one, seed):
        scopes.append(task_budget.current().scope)
        return endtoend.Played([step(0, 0)], [(5 * MS, 6 * MS)], [looked(0, 0, 5 * MS, answered=800 * MS)], 900 * MS,
                               failed=budget.Capped("its cap is $1.50") if one.scene == "dialog" else None)
    monkeypatch.setattr(endtoend, "played", played)
    monkeypatch.setattr(endtoend.guards, "check_ready", lambda reader: alone.append(reader))
    monkeypatch.setattr(env_bootstrap, "load_env_once", lambda: True)
    burst, dialog, never = case(), endtoend.Case("dialog", "dark", {}, ("dw_look",), "window_1536", "look"), case()
    with pytest.raises(budget.Capped):
        asyncio.run(endtoend.run_cases(stood_in.run, [burst, dialog, never], seed=1, target="window",
                                       os_reader="reader"))
    assert [row["case"].get("cold") for row in samples(stood_in.run, "look")] == [1, None]   # the run's first only
    assert scopes == [budget.RUN_PROFILE] * 2 and alone == ["reader"] * 2 and stood_in.closed == 1
    assert [(row["scenario"], row["outcome"]) for row in samples(stood_in.run, "end_to_end")] == [("burst", "ok"),
                                                                                                  ("dialog", "cut")]


def test_a_mind_that_is_not_answering_is_said_once_and_never_asked(stood_in, monkeypatch):
    async def down():
        return "connection refused"
    monkeypatch.setattr(ask, "mind_reachable", down)
    dead = asyncio.run(endtoend._unreachable(stood_in.run, case(cascade=("mind", "claude_observe"))))
    (row,) = samples(stood_in.run, "understand")
    assert dead == {"mind"} and (row["outcome"], row["why"], row["case"]["path"]) == ("unreachable",
                                                                                    "connection refused", "mind")


def test_end_to_end_is_a_command_with_no_way_to_ask_for_the_whole_display():
    args = cli._arguments(["end-to-end", "--condition", "quiet", "--scene", "burst", "--path", "claude_observe"])
    assert cli.LEVELS["end-to-end"] == (4, endtoend)
    (planned,) = cli._cases(args, "dark")
    assert planned.cascade == ("claude_observe",) and endtoend.describe([planned])[0]["scene"] == "burst"
    with pytest.raises(SystemExit):
        cli._arguments(["end-to-end", "--condition", "quiet", "--allow-full-display"])
    assert 4 not in settings.whole_numbers("full_display", "levels")


# ------------------------------------------------------------------ Phase 2b: the understand stage
def test_the_phase2b_design_is_planned_by_name_and_named_in_its_rows():
    cases = endtoend.plan(["burst"], "dark", design=endtoend.PHASE2B)
    assert [c.design for c in cases] == ["phase2b"] and cases[0].named() == {"theme": "dark", "design": "phase2b"}
    assert "cascade" in endtoend.plan(["burst"], "dark")[0].named()          # today's rows are as they were
    with pytest.raises(Refused, match="--design"):
        endtoend.plan(["burst"], "dark", design="tomorrow")


def test_the_stages_lanes_are_the_benchmarks_own_paths():
    assert endtoend.stage_path("primary") == "claude_observe" and endtoend.stage_path("second") == "dw_look"


class StagedPipeline(Pipeline):
    """The production pipeline's shape the stage reads: async subscribers awaited, the kept frame
    (its number, regions and scale) as ``latest_frame``."""
    stream_epoch = 1

    def __init__(self):
        super().__init__()
        self.latest_frame, self.number, self.pending = None, 0, []

    async def start(self):
        self.started += 1
        asyncio.get_running_loop().call_soon(self.hand, frame(0))

    def hand(self, pixels):
        self.pending.append(asyncio.ensure_future(self._hand(pixels)))

    async def _hand(self, pixels):
        self.reader.last_info = {"capture_ns": time.monotonic_ns()}
        self._next = SimpleNamespace(data=pixels)
        self._take_frame(self.reader)
        self.number += 1
        h, w = pixels.shape[:2]
        self.latest_frame = SimpleNamespace(data=pixels, frame_number=self.number, timestamp=0.0, scale_factor=1.0,
                                            width=w, height=h, regions=((0, 0, w, h // 4),))
        for callback in self.subscribers:
            said = callback(pixels, self.number, 0.0)
            if asyncio.iscoroutine(said):
                await said


class StagedWindow(Window):
    ready = {"pid": 1, "window_id": 2, "bundle_id": "org.python.python"}

    async def play(self):
        for index in range(3):
            self.draw(index)
            await asyncio.gather(*self.pipeline.pending)
            await asyncio.sleep(0.4)                     # quiet between steps: each is a step change
        return self.drawn


def staged(state, monkeypatch, said="a build step", facts_ok=True):
    from backend.core.frame_gate import FrameFacts
    from backend.vision.understand import engine, lanes

    async def read(self):
        view = {"ok": facts_ok, "elements": []}
        return FrameFacts(ax_view=view, secure_input=SimpleNamespace(enabled=False), bundle_id="org.python.python")

    async def asked(path, question, look, job):
        state.asked.append((path["via"], job, question))
        return lanes.Answer(outcome="ok", text=said, model=path["job"], usd=0.0001,
                            stages={"ttft_ms": 300.0, "total_ms": 500.0})
    monkeypatch.setattr(endtoend.OwnWindowTarget, "read", read)
    monkeypatch.setattr(engine, "ask_path", asked)

    async def go():
        pipeline = StagedPipeline()
        with budget.run_scope("r1"):
            found = await endtoend._staged(StagedWindow(pipeline, state), pipeline)
        return found, pipeline
    return asyncio.run(go())


def test_the_stage_understands_each_step_from_its_crop_under_the_runs_own_ledger_job(stood_in, monkeypatch):
    found, pipeline = staged(stood_in, monkeypatch)
    assert (pipeline.started, pipeline.stopped, found.failed) == (1, 1, None)
    assert len(found.looks) == 3 and all(look.understood for look in found.looks)
    assert [look.index for look in found.looks] == [1, 2, 3]   # the frame before the scene is never asked about
    assert {via for via, _job, _q in stood_in.asked} == {"claude"} and stood_in.asked[0][1] == "sight_bench:phase2b"
    assert found.looks[0].tried[0][0] == "claude_observe"
    assert found.stage["looks"] == 3 and found.stage["refused"] == 0
    endtoend.placed(found)
    assert [endtoend.step_outcome(n, found.looks)[0] for n in range(3)] == ["ok", "ok", "ok"]


def test_the_stage_is_given_the_test_windows_own_frame_and_no_other_picture():
    from backend.core.egress_verdict import CLEAN
    from backend.vision import outgoing_picture

    target, shown = endtoend.OwnWindowTarget(StagedWindow.ready), frame(0, scale=2.0)
    made = asyncio.run(target.picture(SimpleNamespace(latest_frame=SimpleNamespace(data=shown))))
    height, width = shown.shape[:2]
    scale = endtoend.own_window(shown)
    assert made.pixels is shown and made.boxes == () and made.secrets == CLEAN
    assert scale == pytest.approx(2.0) and made.place.origin == (0.0, 0.0)
    assert made.place.pixels == (width, height) and tuple(made.place.size) == (width / scale, height / scale)
    for other in (None, SimpleNamespace(data=shown[:50, :50])):
        with pytest.raises(outgoing_picture.NoPicture, match="not_the_test_window"):
            asyncio.run(target.picture(SimpleNamespace(latest_frame=other)))


def test_the_stages_crops_refused_by_the_screen_gate_are_counted_and_never_sent(stood_in, monkeypatch):
    found, _ = staged(stood_in, monkeypatch, facts_ok=False)
    assert found.looks == [] and stood_in.asked == [] and found.stage["refused"] == 3
    assert found.stage["refused_ax_unavailable"] == 3 and found.stage["toctou_retries"] == 0   # final at once


def test_a_frame_that_is_not_the_test_window_halts_the_stage_and_nothing_more_is_sent(stood_in, monkeypatch):
    real = endtoend.own_window
    seen = []

    def own_window(pixels):
        if not any(pixels is one for one in seen):       # (asked again of a frame that is to be sent)
            seen.append(pixels)
        if len(seen) == 3:                               # the scene's second step: not the window
            raise endtoend.Refused("not the test window")
        return real(pixels)
    monkeypatch.setattr(endtoend, "own_window", own_window)
    found, _ = staged(stood_in, monkeypatch)
    assert len(stood_in.asked) == 1 and [look.index for look in found.looks] == [1]


def test_a_staged_case_is_recorded_with_what_the_stage_counted(stood_in, monkeypatch):
    found, _ = staged(stood_in, monkeypatch)
    c = endtoend.plan(["burst"], "dark", design=endtoend.PHASE2B)[0]
    endtoend.record(stood_in.run, c, found)
    stage = samples(stood_in.run, "stage")
    assert stage and stage[0]["metrics"]["looks"] == 3 and stage[0]["case"]["design"] == "phase2b"
    looks = samples(stood_in.run, "look")
    assert looks[0]["provider_path"] == "claude" and looks[0]["case"]["answered_by"] == "claude_observe"
