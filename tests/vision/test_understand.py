"""Sight's understand stage (Phase 2b): settle, spend, flow, the bracket, hedge, crops, the prompt's
prefix order, and the stage end to end against the real screen gate. Every clock is virtual or
the test's own; nothing is sent to a provider."""
from __future__ import annotations

import asyncio
import io
import random
from types import SimpleNamespace as NS
from typing import Any, List

import numpy as np
import pytest

from backend.core.ouroboros.governance.sense_baseline import P2Quantile
from backend.vision import outgoing_picture
from backend.vision.understand import bracket, crops, engine, flow, hedge, lanes, settle, spend
from tests.support import painted_stand_in
from tests.support.painted_stand_in import painted


class Clock:
    def __init__(self, at: float = 100.0) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


def run(coro: Any) -> Any:
    return asyncio.run(coro)


# -- P-squared ------------------------------------------------------------------------------------

def test_the_p2_estimate_tracks_the_true_quantile_of_a_long_tail():
    r = random.Random(7)
    for p in (0.5, 0.95):
        est, xs = P2Quantile(p), [r.lognormvariate(0, 0.6) for _ in range(4000)]
        for x in xs:
            est.add(x)
        assert est.value() == pytest.approx(float(np.quantile(xs, p)), rel=0.05)


def test_the_p2_estimate_is_exact_before_five_readings():
    est = P2Quantile(0.5)
    assert est.value() is None
    for x in (5.0, 1.0, 3.0):
        est.add(x)
    assert est.value() == 3.0 and est.count == 3
    with pytest.raises(ValueError):
        P2Quantile(1.0)


def test_the_p2_markers_stay_in_order_however_heavy_the_tail():
    """A parabolic step that would leave its neighbours' bracket is taken linearly instead: the
    markers' heights never cross, so the estimate is always one of the data's own heights' order."""
    for seed in range(10):
        r, est = random.Random(seed), P2Quantile(0.95)
        for _ in range(500):
            est.add(r.paretovariate(0.8))                    # no mean: the parabola overshoots
            assert est._q == sorted(est._q), seed


# -- settle ---------------------------------------------------------------------------------------

SETTLE = settle.Settings(quiet_gap_s=0.25, drift_s=0.05, threshold_s=0.3, gap_weight=0.5, coalesce_factor=3.0,
                         coalesce_floor_s=0.15, max_coalesce_s=1.0)


def test_a_step_change_after_quiet_is_asked_at_once():
    s = settle.Settle(SETTLE)
    assert s.observe(10.0) == settle.NOW and s.due_at() is None
    assert s.observe(15.0) == settle.NOW                     # five quiet seconds later: another step


def test_a_run_of_changes_is_held_and_asked_once_it_stops_or_at_the_freshness_bound():
    s = settle.Settle(SETTLE)
    at, said = 10.0, []
    for _ in range(6):
        said.append(s.observe(at))
        at += 0.05
    assert said[:2] == [settle.NOW, settle.NOW] and said[-1] == settle.HOLD and s.moving
    held_from = 10.0 + 0.05 * said.index(settle.HOLD)
    due = s.due_at()
    assert due == pytest.approx(min(10.25 + max(3 * 0.05, 0.15), held_from + 1.0))
    for _ in range(40):                                      # the motion goes on and on
        s.observe(at)
        at += 0.05
    assert s.due_at() == pytest.approx(held_from + 1.0)      # never later than max_coalesce_s
    s.asked()
    assert s.due_at() is None


def test_changes_only_a_little_quicker_than_quiet_are_steps_the_drift_forgives():
    """CUSUM's drift: a steady stream a hair under the quiet gap (an animation, a ticking clock)
    never adds up to motion, so each change is asked about as a step."""
    s, at = settle.Settle(SETTLE), 0.0
    for _ in range(40):
        at += SETTLE.quiet_gap_s - SETTLE.drift_s / 2
        assert s.observe(at) == settle.NOW


def test_after_the_motion_stops_the_next_change_is_a_step_again():
    s = settle.Settle(SETTLE)
    for i in range(6):
        s.observe(10.0 + 0.05 * i)
    assert s.observe(12.0) == settle.NOW and not s.moving


def test_settle_bounds_are_refused_when_incomplete_or_inconsistent():
    whole = SETTLE.__dict__
    with pytest.raises(ValueError, match="sight.understand.settle"):
        settle.settings({k: v for k, v in whole.items() if k != "drift_s"})
    for bad in ({"gap_weight": 0}, {"coalesce_floor_s": 2.0}, {"threshold_s": 0}, {"drift_s": -1},
                {"quiet_gap_s": True}):
        with pytest.raises(ValueError):
            settle.settings({**whole, **bad})
    assert settle.settings(dict(whole)) == SETTLE


# -- spend ----------------------------------------------------------------------------------------

SPEND = spend.Settings(budget_usd_per_hour=0.36, rate_tau_s=100.0, kp=1.0, ki=0.5, damping=0.5, min_gap_s=0.5,
                       max_gap_s=30.0)


def ledger_run(c: spend.SpendControl, spends, start: float = 0.0, every: float = 1.0) -> float:
    """The ledger's running total, read once a step, as each look's cost lands in it."""
    total, at = 0.0, start
    c.observe(total, at)
    for usd in spends:
        at += every
        total += usd
        c.observe(total, at)
        c.read(at)
    return at


def test_under_budget_the_looks_are_as_close_as_allowed():
    c = spend.SpendControl(SPEND, 0.0)
    ledger_run(c, [0.0001])
    assert c.gap_s(2.0) == pytest.approx(0.5)


def test_over_budget_the_pressure_rises_damped_and_falls_back_when_spending_stops():
    c = spend.SpendControl(SPEND, 0.0)
    at = ledger_run(c, [0.01] * 10)                          # $0.10 in 10 s: ~$36/h against $0.36/h
    first, second = c.read(at), c.read(at)
    assert 0 < first < second <= 1.0                         # damped: it moves part of the way each reading
    assert c.gap_s(at + 1) > 15.0
    for t in range(11, 3000, 50):
        c.read(float(t))                                     # nothing spent for most of an hour
    assert c.read(3000.0) < 0.05 and c.rate_usd_per_hour(3000.0) < 0.36


def test_what_counts_is_the_ledgers_total_not_what_a_look_said_it_cost():
    """A hedge's losing leg and a cancelled look never come back as an answer: they are only in
    the ledger. Its total growing is spend, whoever spent it."""
    told, ledger = spend.SpendControl(SPEND, 0.0), spend.SpendControl(SPEND, 0.0)
    ledger_run(told, [0.0] * 10)
    ledger_run(ledger, [0.01] * 10)
    assert ledger.rate_usd_per_hour(10.0) > 10 * told.rate_usd_per_hour(10.0)
    assert ledger.read(10.0) > told.read(10.0)


def test_a_hold_settled_below_what_it_held_corrects_the_rate_down_never_below_zero():
    c = spend.SpendControl(SPEND, 0.0)
    c.observe(0.0, 0.0)
    c.observe(0.05, 1.0)                                     # a look held at its ceiling
    high = c.rate_usd_per_hour(1.0)
    c.observe(0.01, 2.0)                                     # ... settled at what it used
    assert 0.0 <= c.rate_usd_per_hour(2.0) < high
    c.observe(-5.0, 3.0)
    assert c.rate_usd_per_hour(3.0) == 0.0


def test_a_ledger_that_cannot_be_read_is_full_pressure_until_it_can():
    c = spend.SpendControl(SPEND, 0.0)
    c.unreadable(1.0)
    assert c.read(1.0) == 1.0 and c.gap_s(1.0) == pytest.approx(30.0)
    c.observe(0.0, 2.0)
    assert c.read(2.0) < 1.0


def test_a_busy_minute_does_not_hold_the_brakes_on_long_after():
    """Anti-windup: while the output is saturated the integral stops growing, so once spending
    stops the pressure falls with the rate, not after the integral unwinds."""
    c = spend.SpendControl(SPEND, 0.0)
    at = ledger_run(c, [0.05] * 60)                          # far over budget for a minute: saturated
    assert c.pressure > 0.9 and c._integral < 1.0 / SPEND.ki
    for t in range(int(at) + 1, int(at) + 600, 5):
        c.read(float(t))
    assert c.read(at + 600) < 0.2                            # ten minutes later the brakes are off


def test_a_quiet_hour_banks_no_credit_for_a_burst():
    c = spend.SpendControl(SPEND, 0.0)
    for t in range(0, 2700, 10):                             # 45 quiet minutes
        c.observe(0.0, float(t))
        c.read(float(t))
    assert c._integral == 0.0
    at = ledger_run(c, [0.01] * 10, start=2700.0)            # a burst: the brakes come on at once
    assert c.read(at) > 0.3


def test_the_integral_never_goes_below_zero_however_long_the_quiet():
    """Wound up by a spell a little over budget, then one reading after a long quiet: the
    integral stops at zero, so the next burst meets the brakes as a fresh controller would."""
    c, fresh = spend.SpendControl(SPEND, 0.0), spend.SpendControl(SPEND, 0.0)
    c._integral = 1.5                                        # wound up, its output not saturated
    c.read(5000.0)                                           # one reading after 5000 s of nothing spent
    assert c._integral == 0.0
    for control in (c, fresh):
        control.pressure = 0.0
    at = ledger_run(c, [0.01] * 10, start=5000.0)
    ledger_run(fresh, [0.01] * 10, start=5000.0)
    assert c.read(at) == pytest.approx(fresh.read(at))


def test_spend_bounds_are_refused_when_unsafe():
    whole = SPEND.__dict__
    for bad in ({"budget_usd_per_hour": 0}, {"damping": 0}, {"damping": 1.5}, {"min_gap_s": 40}, {"ki": 0},
                {"rate_tau_s": 0}):
        with pytest.raises(ValueError):
            spend.settings({**whole, **bad})


# -- flow: one overwrite slot -------------------------------------------------------------------

def test_the_flow_bounds_come_from_the_policy_and_are_refused_out_of_range():
    assert flow.settings() == flow.Settings(max_in_flight=1, max_toctou_retries=2)
    assert flow.settings({"max_in_flight": 2, "max_toctou_retries": 0}).max_in_flight == 2
    for bad in ({"max_in_flight": 0, "max_toctou_retries": 1}, {"max_in_flight": 1, "max_toctou_retries": -1},
                {"max_in_flight": 1.5, "max_toctou_retries": 1}, {"max_in_flight": 1}):
        with pytest.raises(ValueError):
            flow.settings(bad)


def test_the_slot_keeps_the_newest_change_and_every_region_since_it_was_last_taken():
    slot = flow.Pending(limit=4)
    assert slot.empty and slot.take() is None
    slot.put(NS(frame_number=1, regions=((0, 0, 10, 10),)))
    slot.put(NS(frame_number=2, regions=((20, 20, 30, 30),)))
    taken = slot.take()
    assert taken.frame.frame_number == 2 and taken.regions == ((0, 0, 10, 10), (20, 20, 30, 30))
    assert slot.coalesced == 1 and slot.empty and slot.take() is None
    slot.put(NS(frame_number=3, regions=((1, 1, 2, 2),)))
    assert slot.take().regions == ((1, 1, 2, 2),)                                 # nothing of the last look's


def test_the_slot_holds_bounded_memory_however_long_the_motion():
    slot = flow.Pending(limit=2)
    for n in range(1, 61):                                   # a second of video at 60 a second
        slot.put(NS(frame_number=n, regions=((n, n, n + 5, n + 5),)))
    taken = slot.take()
    assert len(taken.regions) <= 2 and taken.frame.frame_number == 60 and slot.coalesced == 59
    x0, y0, x1, y1 = crops.hull(taken.regions)
    assert (x0, y0, x1, y1) == (1, 1, 65, 65)                # every change's region still covered


def test_a_looks_picture_is_the_newest_frame_with_every_region_changed_since():
    first = flow.Taken(NS(frame_number=1, regions=((0, 0, 5, 5),)), ((0, 0, 5, 5),))
    waiting = flow.Taken(NS(frame_number=2), ((10, 10, 15, 15),))
    newest = NS(frame_number=3, regions=((20, 20, 25, 25),))                # kept, not yet heard
    joined = flow.joined(first, newest, waiting)
    assert joined.frame is newest and joined.regions == ((0, 0, 5, 5), (10, 10, 15, 15), (20, 20, 25, 25))
    same = flow.joined(first, NS(frame_number=2, regions=((10, 10, 15, 15),)), waiting)
    assert same.regions == ((0, 0, 5, 5), (10, 10, 15, 15))                   # held already: not twice
    assert flow.joined(first, first.frame, None).regions == ((0, 0, 5, 5),)
    again = flow.joined(first, NS(frame_number=9), flow.Taken(NS(frame_number=8), ((0, 0, 5, 5),)))
    assert again.regions == ((0, 0, 5, 5),)                                    # the same line changed twice: one crop


# -- bracket: the window's security state ---------------------------------------------------------

def reading(elements=(), enabled=False, bundle="com.apple.TextEdit", **view_keys):
    from backend.core.frame_gate import FrameFacts
    view = {"ok": True, "elements": [dict(e) for e in elements], "window_id": 7, **view_keys}
    return FrameFacts(ax_view=view, secure_input=NS(enabled=enabled), bundle_id=bundle)


def test_text_changing_and_focus_between_ordinary_fields_are_not_security_changes():
    typed = {"role": "AXTextArea", "focused": True, "label": "Body", "value": "hello", "caret": 5}
    more = {**typed, "value": "hello world", "caret": 11, "frame": [0, 0, 300, 400], "subrole": "AXSearchField"}
    plain = {"role": "AXStaticText", "label": "Build step 1 of 10"}
    assert bracket.mark(3, reading([typed, plain])) == bracket.mark(3, reading([more, {**plain, "label": "step 2"}]))
    elsewhere = [{**typed, "focused": False}, {"role": "AXButton", "label": "OK", "focused": True}]
    assert bracket.mark(3, reading([typed])) == bracket.mark(3, reading(elsewhere))


def test_each_security_fact_changes_the_mark():
    field = {"role": "AXTextField", "subrole": "AXSecureTextField", "secure": True, "frame": [10, 10, 200, 30]}
    base = bracket.mark(3, reading([field]))
    changed = [bracket.mark(3, reading([{**field, "frame": [10, 60, 200, 30]}])),       # the password field moved
               bracket.mark(3, reading([])),                                           # ... or went
               bracket.mark(3, reading([field, {**field, "frame": [10, 60, 200, 30]}])),   # a second one
               bracket.mark(3, reading([field], enabled=True)),                        # secure entry
               bracket.mark(3, reading([field], bundle="com.1password.1password")),
               bracket.mark(3, reading([field], window_id=8)),
               bracket.mark(3, reading([field], dialog=True)),
               bracket.mark(3, reading([field], url="https://bank.example")),
               bracket.mark(3, reading([field], menu={"items": 3})),
               bracket.mark(3, reading([field], truncated=True)),
               bracket.mark(3, reading([field], ok=False)),
               bracket.mark(3, reading([{**field, "focused": True}])),                  # the password field took focus
               bracket.mark(4, reading([field]))]                                      # a new stream epoch
    assert all(mark != base for mark in changed) and len(set(changed)) == len(changed)


def test_an_unreadable_window_is_a_state_its_own_check_refuses_never_a_frame_change():
    from backend.core.frame_gate import FrameFacts
    blind = FrameFacts(ax_view=None, secure_input=None, bundle_id="")
    assert bracket.mark(1, blind) == bracket.mark(1, blind) != bracket.mark(1, reading())
    gated = bracket.for_gate(blind, [b"j"], bracket.mark(1, blind), None)
    assert gated.images == [b"j"] and gated.mark_after is None and gated.ax_view is None


# -- hedge ----------------------------------------------------------------------------------------

HEDGE = hedge.Settings(quantile=0.9, min_samples=5, cold_hedge_s=0.05)


def answer(text: str = "ok", outcome: str = "ok") -> lanes.Answer:
    return lanes.Answer(outcome=outcome, text=text)


def test_a_fast_primary_is_never_hedged():
    async def go():
        h, asked = hedge.Hedge(HEDGE, Clock()), []

        async def second():
            asked.append(1)
            return answer("second")
        got = await h.ask(lambda: asyncio.sleep(0, answer("primary")), second)
        return got[1], asked, h.hedged
    assert run(go()) == ("primary", [], 0)


def test_a_slow_primary_is_hedged_and_the_first_good_answer_wins():
    async def go():
        h = hedge.Hedge(HEDGE, Clock())

        async def slow():
            await asyncio.sleep(5)
            return answer("primary")
        got, lane = await h.ask(slow, lambda: asyncio.sleep(0, answer("second")))
        return got.text, lane, h.hedged
    assert run(go()) == ("second", "second", 1)


def test_a_failed_primary_is_asked_of_the_second_at_once_and_a_bad_second_leaves_the_last_answer():
    async def go():
        h = hedge.Hedge(HEDGE, Clock())
        failed = await h.ask(lambda: asyncio.sleep(0, answer("", "auth")), lambda: asyncio.sleep(0, answer("dw")))

        async def boom():
            raise RuntimeError("down")
        both = await h.ask(boom, lambda: asyncio.sleep(0, answer("", "timeout")))
        return failed[1], both[0].outcome, both[1]
    assert run(go()) == ("second", "timeout", "second")


def test_the_hedge_waits_for_the_primarys_own_tail_once_it_is_known():
    clock = Clock(0.0)
    h = hedge.Hedge(HEDGE, clock)
    assert h.after_s() == 0.05                               # cold
    for t in (0.2, 0.3, 0.25, 0.4, 0.35, 0.3, 0.28):
        h.tail.add(t)
    assert 0.3 <= h.after_s() <= 0.4


def test_a_primary_cut_off_by_the_second_still_teaches_its_tail():
    async def go():
        clock = Clock(0.0)
        h = hedge.Hedge(HEDGE, clock)

        async def slow():
            await asyncio.sleep(5)
            return answer()

        async def second():
            clock.at = 2.0
            return answer("dw")
        await h.ask(slow, second)
        return h.tail.count, h.tail.value()
    assert run(go()) == (1, 2.0)


def test_a_failed_primary_does_not_teach_its_tail():
    async def go():
        h = hedge.Hedge(HEDGE, Clock())
        await h.ask(lambda: asyncio.sleep(0, answer("", "auth")), lambda: asyncio.sleep(0, answer()))
        return h.tail.count
    assert run(go()) == 0


@pytest.fixture(autouse=True)
def the_way_out(monkeypatch):
    """The one way out stood in: what the pipeline shows now, nothing in it private."""
    monkeypatch.setattr(outgoing_picture, "of", painted_stand_in.of)


# -- crops ----------------------------------------------------------------------------------------

CROPS = crops.Settings(small_crop_retina_pt=24.0, ocr_confidence_retina_threshold=0.6, max_crops=2, jpeg_quality=80)


def jpeg_size(data: bytes):
    from PIL import Image
    return Image.open(io.BytesIO(data)).size


def test_a_crop_goes_at_points_unless_it_is_short_or_unsure():
    tall = (0, 0, 200, 100)                                  # 50 pt tall at 2 px/pt
    assert crops.resolution(tall, 2.0, CROPS) == crops.POINTS
    assert crops.resolution((0, 0, 200, 40), 2.0, CROPS) == crops.PIXELS     # 20 pt: short
    assert crops.resolution(tall, 2.0, CROPS, confidence=0.4) == crops.PIXELS
    assert crops.resolution(tall, 2.0, CROPS, confidence=0.9) == crops.POINTS
    assert crops.resolution((0, 0, 200, 10), 1.0, CROPS) == crops.POINTS     # no Retina: points are pixels


def test_crops_are_cut_where_the_frame_changed_and_scaled_to_points():
    frame = np.zeros((300, 400, 3), dtype=np.uint8)
    frame[100:200, 100:300] = 255
    cut = crops.cut(painted(frame), [(100, 100, 300, 200), (0, 0, 40, 20)], 2.0, CROPS)
    assert [c.resolution for c in cut] == [crops.POINTS, crops.PIXELS]
    assert cut[0].size == (100, 50) and jpeg_size(cut[0].jpeg) == (100, 50)
    assert cut[0].box_pt == (50.0, 50.0, 150.0, 100.0) and cut[1].size == (40, 20)


def test_more_regions_than_allowed_go_as_the_one_box_that_holds_them():
    frame = np.zeros((300, 400, 3), dtype=np.uint8)
    cut = crops.cut(painted(frame), [(0, 0, 10, 60), (100, 0, 110, 60), (200, 0, 210, 60)], 1.0, CROPS)
    assert [c.box_px for c in cut] == [(0, 0, 210, 60)]
    assert crops.cut(painted(frame), [(5, 5, 5, 9)], 1.0, CROPS) == []


def test_a_thin_change_keeps_a_pixel_a_flat_one_is_dropped_and_an_unread_scale_is_one_to_one():
    frame = painted(np.zeros((300, 400, 3), dtype=np.uint8))
    [thin] = crops.cut(frame, [(0, 0, 1, 200)], 4.0, CROPS)
    assert thin.size == (1, 50)
    [line] = crops.cut(frame, [(0, 0, 200, 1)], 4.0, crops.Settings(0.0, 0.6, 2, 80))
    assert line.size == (50, 1)
    assert crops.cut(frame, [(5, 5, 9, 5)], 1.0, CROPS) == [] and len(crops.cut(frame, [(0, 50, 10, 60)], 1.0, CROPS)) == 1
    for unread in (0.0, -1.0):
        [whole] = crops.cut(frame, [(1, 2, 101, 202)], unread, CROPS)
        assert whole.box_pt == (1.0, 2.0, 101.0, 202.0) and whole.size == (100, 200)
    [half] = crops.cut(frame, [(0, 0, 100, 100)], 0.5, CROPS)            # a scale under one is still a scale
    assert half.box_pt == (0.0, 0.0, 200.0, 200.0)


def test_the_retina_bounds_are_the_locks_own_keys():
    top = {"small_crop_retina_pt": 24, "ocr_confidence_retina_threshold": 0.6}
    assert crops.settings({"max_crops": 2, "jpeg_quality": 80}, top) == CROPS
    with pytest.raises(ValueError):
        crops.settings({"max_crops": 2, "jpeg_quality": 80}, {"small_crop_retina_pt": 24})
    with pytest.raises(ValueError):
        crops.settings({"max_crops": 0, "jpeg_quality": 80}, top)


# -- the prompt -----------------------------------------------------------------------------------

def test_the_prompt_is_in_prefix_order_for_the_cache():
    asked = lanes.Asked("understand", "RUBRIC", "What changed?", (b"a", b"b"), 160, context="SCENE")
    claude = lanes.claude_payload(asked)
    assert claude["system"][0]["text"] == "RUBRIC" and claude["system"][0]["cache_control"]
    kinds = [part["type"] for part in claude["messages"][0]["content"]]
    assert kinds == ["text", "image", "image", "text"]
    assert claude["messages"][0]["content"][0]["text"] == "SCENE"
    openai = lanes.openai_messages(asked)
    assert openai[0] == {"role": "system", "content": "RUBRIC"}
    assert [p["type"] for p in openai[1]["content"]] == ["text", "image_url", "image_url", "text"]
    bare = lanes.openai_messages(lanes.Asked("r", "i", "q", (b"a",), 10))
    assert [p["type"] for p in bare[1]["content"]] == ["image_url", "text"]


def test_an_answer_is_good_only_when_it_said_something():
    assert lanes.Answer(text="a dialog opened").ok
    assert not lanes.Answer(text="  ").ok and not lanes.Answer(outcome="timeout", text="x").ok


# -- the stage ------------------------------------------------------------------------------------

LOOK = engine.Look(role="understand", instruction="RUBRIC", question="What changed?", max_tokens=160,
                   answer_timeout_s=5, first_token_timeout_s=2, primary={"via": "claude", "job": "screen_observation"},
                   second={"via": "doubleword", "job": "screen_understand_second"})
QUICK = settle.Settings(quiet_gap_s=0.25, drift_s=0.05, threshold_s=0.3, gap_weight=0.5, coalesce_factor=1.0,
                        coalesce_floor_s=0.01, max_coalesce_s=0.05)
FREE = spend.Settings(budget_usd_per_hour=100.0, rate_tau_s=100.0, kp=1.0, ki=0.5, damping=0.5, min_gap_s=0.0,
                      max_gap_s=1.0)


def bounds(**changed: Any) -> engine.Bounds:
    base = dict(settle=QUICK, spend=FREE, hedge=hedge.Settings(0.9, 5, 5.0), crops=CROPS, look=LOOK,
                flow=flow.Settings(max_in_flight=1, max_toctou_retries=2))
    return engine.Bounds(**{**base, **changed})


class Target:
    """A window whose facts the strict profile clears (or, with *secure*, refuses).
    *before_read*: what happens on the screen just before the n-th reading; *sheet*: whether a
    sheet is open at the n-th reading (a security change no other check refuses)."""

    def __init__(self, own: bool = True, secure: bool = False, before_read: Any = None,
                 sheet: Any = None) -> None:
        self.own_pictures = own
        self.secure = secure
        self.sheet = sheet or (lambda n: False)
        self.before_read = before_read
        self.reads = 0

    async def picture(self, stream):
        return await outgoing_picture.of(stream)

    async def read(self):
        from backend.core.frame_gate import FrameFacts
        self.reads += 1
        if self.before_read is not None:
            self.before_read(self.reads)
        view = {"ok": True, "elements": [{"label": "Password", "secure": True}] if self.secure else [],
                "dialog": self.sheet(self.reads)}
        return FrameFacts(ax_view=view, secure_input=NS(enabled=False), bundle_id="com.apple.TextEdit")


class Pipeline:
    def __init__(self) -> None:
        self.subs: List[Any] = []
        self.latest_frame: Any = None
        self.stream_epoch = 3

    def subscribe(self, callback) -> None:
        self.subs.append(callback)

    async def keep(self, frame) -> None:
        self.latest_frame = frame
        for sub in self.subs:
            await sub(frame.data, frame.frame_number, frame.timestamp)


def frame(number: int, regions=((100, 100, 300, 200),), scale: float = 2.0) -> Any:
    data = np.zeros((300, 400, 3), dtype=np.uint8)
    data[100:200, 100:300] = number % 255
    return NS(data=data, width=400, height=300, timestamp=0.0, frame_number=number, scale_factor=scale,
              regions=tuple(regions))


class Ledger:
    """The spend ledger stood in: every call is held at its cost before it leaves (as
    ``paid_call`` holds it), so a cancelled or losing call is in the total too."""

    def __init__(self) -> None:
        self.total, self.reads = 0.0, 0

    async def __call__(self) -> float:
        self.reads += 1
        return self.total


def asker(script: dict, calls: List[Any], ledger: "Ledger" = None):
    async def ask(path, asked, look, job):
        calls.append((path["via"], asked))
        if ledger is not None:
            ledger.total += 0.0001                           # held before it leaves
        delay, said = script[path["via"]]
        await asyncio.sleep(delay)
        return lanes.Answer(outcome="ok" if said else "empty", text=said, model=path["job"], usd=0.0001)
    return ask


async def settle_down(stage: engine.Understand) -> None:
    assert await stage.drained(5.0)


def test_the_stage_is_shut_until_the_terms_are_verified(monkeypatch):
    assert engine.terms_verified({"continuous_egress_terms_verified": True})
    assert not engine.terms_verified({"continuous_egress_terms_verified": "true"})
    assert not engine.terms_verified({})
    monkeypatch.setattr(engine, "terms_verified", lambda top=None: False)
    with pytest.raises(engine.TermsNotVerified, match="continuous_egress_terms_verified"):
        engine.Understand(Target(own=False), bounds())
    engine.Understand(Target(own=True), bounds())             # the benchmark's own test window


def test_a_step_change_is_understood_from_its_crops_through_the_gate():
    async def go():
        calls, heard = [], []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=asker({"claude": (0, "a dialog opened"),
                                                                  "doubleword": (0, "x")}, calls))
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return calls, heard, stage.counts
    calls, heard, counts = run(go())
    assert [c[0] for c in calls] == ["claude"]
    sent = calls[0][1]
    assert len(sent.pictures) == 1 and jpeg_size(sent.pictures[0]) == (100, 50)      # the region, at points
    assert "x 50-150, y 50-100 (points)" in sent.context and sent.max_tokens == 160
    assert heard[0].text == "a dialog opened" and heard[0].lane == "primary" and heard[0].frame_number == 1
    assert heard[0].regions_pt == ((50.0, 50.0, 150.0, 100.0),) and counts["looks"] == 1
    assert heard[0].answer is not None and heard[0].asked_at > 0


def test_crops_the_gate_refuses_never_leave():
    async def go():
        calls = []
        stage = engine.Understand(Target(secure=True), bounds(), spent=Ledger(), ask=asker({"claude": (0, "x"),
                                                                             "doubleword": (0, "x")}, calls))
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return calls, stage.counts, stage.last, stage._target.reads
    calls, counts, last, reads = run(go())
    assert (calls, counts["refused"], last) == ([], 1, None)
    assert counts["refused_secure_text_field"] == 1 and counts["toctou_retries"] == 0 and reads == 2   # final at once


def test_new_pixels_while_the_crops_are_checked_are_not_a_refusal():
    """At the display's refresh a moving window always has new pixels in the tens of ms its
    controls take to read: that refused the first change of the 2026-12-15 burst. The window's
    security state held, so the crops leave, and the picture is the newest kept frame."""
    async def go():
        calls, heard, pipe = [], [], Pipeline()

        def screen_moves(n):
            pipe.latest_frame = frame(n + 1)                 # kept, not yet announced, while it is read
        stage = engine.Understand(Target(before_read=screen_moves), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.on(heard.append)
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return len(calls), [h.frame_number for h in heard], stage.counts
    asks, numbers, counts = run(go())
    assert asks == 1 and numbers == [2] and counts["refused"] == 0 and counts["toctou_retries"] == 0


def test_the_look_asks_about_the_newest_kept_frame_not_the_one_that_woke_it():
    async def go():
        calls, heard, pipe = [], [], Pipeline()
        stage = engine.Understand(Target(), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.on(heard.append)
        stage.attach(pipe)
        await pipe.keep(frame(1))
        pipe.latest_frame = frame(2, regions=((0, 0, 50, 50),))   # kept before the look ran
        await settle_down(stage)
        await stage.close()
        return calls, [h.frame_number for h in heard]
    calls, numbers = run(go())
    assert numbers == [2] and len(calls[0][1].pictures) == 2      # frame 1's region and frame 2's, on frame 2


def test_a_security_state_that_changed_while_checked_is_tried_again_on_the_newest_frame():
    async def go():
        calls, heard, pipe = [], [], Pipeline()
        target = Target(sheet=lambda n: n == 2)                         # a sheet opened during the first try
        stage = engine.Understand(target, bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.on(heard.append)
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return len(calls), len(heard), stage.counts, target.reads
    asks, heard, counts, reads = run(go())
    assert (asks, heard, counts["toctou_retries"], counts["refused"], reads) == (1, 1, 1, 0, 4)


def test_a_security_state_that_keeps_changing_is_refused_once_the_tries_are_spent():
    async def go():
        calls, pipe = [], Pipeline()
        flicker = Target(sheet=lambda n: n % 2 == 0)
        stage = engine.Understand(flicker, bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return calls, stage.counts, flicker.reads
    calls, counts, reads = run(go())
    assert calls == [] and counts["refused"] == 1 and counts["refused_toctou_frame_changed"] == 1
    assert counts["toctou_retries"] == 2 and reads == 6                 # 1 try + max_toctou_retries, then shut


def test_a_stream_restart_between_the_readings_is_tried_again_and_the_answer_carries_the_new_epoch():
    async def go():
        calls, heard, pipe = [], [], Pipeline()

        def restart(n):
            if n == 2:
                pipe.stream_epoch = 4
        stage = engine.Understand(Target(before_read=restart), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.on(heard.append)
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return [h.epoch for h in heard], stage.counts["toctou_retries"]
    assert run(go()) == ([4], 1)


def test_a_newer_change_waits_for_the_look_in_flight_and_never_cancels_it():
    async def go():
        calls, heard = [], []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0.2, "said"), "doubleword": (5, "")}, calls))
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await asyncio.sleep(0.05)
        stage._settle.reset()                                 # the next change is a step too
        await pipe.keep(frame(2))
        waited = not stage._pending.empty and len(stage._flying) == 1
        await settle_down(stage)
        await stage.close()
        return waited, [h.frame_number for h in heard], stage.counts["cancelled"], len(calls)
    assert run(go()) == (True, [1, 2], 0, 2)


def test_an_answer_about_an_older_picture_than_one_heard_is_dropped():
    async def go():
        heard, delays = [], [0.3, 0.01]

        async def ask(path, asked, look, job):
            await asyncio.sleep(delays.pop(0))
            return lanes.Answer(outcome="ok", text="said", model=path["job"], usd=0.0001)
        two = bounds(flow=flow.Settings(max_in_flight=2, max_toctou_retries=0))
        stage = engine.Understand(Target(), two, spent=Ledger(), ask=ask)
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await asyncio.sleep(0.05)                             # the first look's picture is taken
        stage._settle.reset()
        await pipe.keep(frame(2))                             # a second look starts beside it
        await settle_down(stage)
        await stage.close()
        return [h.frame_number for h in heard], stage.counts["stale"], stage.last.frame_number
    assert run(go()) == ([2], 1, 2)


def test_a_stream_restart_cancels_the_look_in_flight_of_the_old_stream():
    async def go():
        heard, delays = [], [5.0, 0.0]

        async def ask(path, asked, look, job):
            await asyncio.sleep(delays.pop(0))
            return lanes.Answer(outcome="ok", text="said", model=path["job"], usd=0.0001)
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=ask)
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(5))
        await asyncio.sleep(0.05)
        pipe.stream_epoch = 4                                 # the stream restarted: its frames count from 1
        stage._settle.reset()
        await pipe.keep(frame(1))
        await settle_down(stage)
        await stage.close()
        return [(h.epoch, h.frame_number) for h in heard], stage.counts["cancelled"]
    assert run(go()) == ([(4, 1)], 1)


def test_while_spend_holds_looks_back_the_newest_change_waits_and_is_asked_once_allowed():
    """The burst's final screen is always reached: the slot keeps the newest change (and every
    region changed) while the spend controller's gap runs, and the timer asks about it then."""
    async def go():
        calls, heard = [], []
        spaced = spend.Settings(budget_usd_per_hour=100.0, rate_tau_s=100.0, kp=1.0, ki=0.5, damping=0.5,
                                min_gap_s=0.15, max_gap_s=0.3)
        stage = engine.Understand(Target(), bounds(spend=spaced), spent=Ledger(),
                                  ask=asker({"claude": (0, "said"), "doubleword": (0, "")}, calls))
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1, regions=((0, 0, 40, 40),)))
        await asyncio.sleep(0.02)
        for n, box in ((2, (100, 0, 140, 40)), (3, (200, 0, 240, 40))):
            stage._settle.reset()
            await pipe.keep(frame(n, regions=(box,)))
        held = not stage._pending.empty and stage._timer is not None
        await settle_down(stage)
        await stage.close()
        return held, [h.frame_number for h in heard], stage.counts["coalesced"], calls[-1][1].context
    held, numbers, coalesced, context = run(go())
    assert held and numbers == [1, 3] and coalesced == 1
    assert "picture 1: x 50-70" in context and "picture 2: x 100-120" in context        # frame 2's region too


def test_a_frame_already_in_a_looks_picture_is_not_asked_about_again():
    async def go():
        calls, pipe = [], Pipeline()

        def kept_meanwhile(n):
            if n == 1:
                pipe.latest_frame = frame(2)                 # kept while read; announced after the look
        stage = engine.Understand(Target(before_read=kept_meanwhile), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        await pipe.keep(frame(2))                            # its announcement comes late
        await settle_down(stage)
        await stage.close()
        return len(calls), stage.counts["frames"]
    assert run(go()) == (1, 1)


def test_a_retry_keeps_every_region_the_first_try_gathered():
    async def go():
        calls, pipe, stage = [], Pipeline(), None

        def changes_during_the_first_read(n):
            if n == 1:
                for number, box in ((2, (0, 0, 40, 40)), (3, (200, 0, 240, 40))):
                    pipe.latest_frame = frame(number, regions=(box,))
                    stage.seen(pipe.latest_frame)
        target = Target(before_read=changes_during_the_first_read, sheet=lambda n: n == 2)
        wide = crops.Settings(small_crop_retina_pt=24.0, ocr_confidence_retina_threshold=0.6, max_crops=4,
                              jpeg_quality=80)
        stage = engine.Understand(target, bounds(crops=wide), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        held = stage._settle.due_at()                       # the changes it took are no longer held
        await stage.close()
        return len(calls), len(calls[0][1].pictures), stage.counts["toctou_retries"], held
    assert run(go()) == (1, 3, 1, None)                      # frame 1's, 2's and 3's regions, in one look


def test_a_change_with_nothing_to_cut_sends_nothing_and_is_no_refusal():
    async def go():
        calls, pipe = [], Pipeline()
        stage = engine.Understand(Target(), bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.attach(pipe)
        await pipe.keep(frame(1, regions=((5, 5, 5, 5),)))  # an empty box
        await settle_down(stage)
        await stage.close()
        return calls, stage.counts["refused"], stage.counts["looks"]
    assert run(go()) == ([], 0, 0)


def test_a_moving_window_is_asked_about_once_it_settles():
    async def go():
        calls, heard = [], []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=asker({"claude": (0, "scrolled"), "doubleword": (0, "")},
                                                                calls))
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        for n in range(1, 8):
            await pipe.keep(frame(n))
            await asyncio.sleep(0.005)
        await settle_down(stage)
        await stage.close()
        return [h.frame_number for h in heard], len(calls)
    numbers, asks = run(go())
    assert numbers[-1] == 7 and asks < 7                     # coalesced, and the newest is the one understood


def test_the_spend_controllers_gap_holds_the_next_look_back():
    async def go():
        calls = []
        tight = spend.Settings(budget_usd_per_hour=100.0, rate_tau_s=100.0, kp=1.0, ki=0.5, damping=0.5,
                               min_gap_s=60.0, max_gap_s=120.0)
        stage = engine.Understand(Target(), bounds(spend=tight), spent=Ledger(), ask=asker({"claude": (0, "a"),
                                                                             "doubleword": (0, "")}, calls))
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        stage._settle.reset()
        await pipe.keep(frame(2))
        await asyncio.sleep(0.05)
        held = not stage._pending.empty and stage._timer is not None
        await stage.close()
        return len(calls), held
    assert run(go()) == (1, True)


def test_a_frame_with_nothing_changed_is_not_asked_about_and_an_unanswered_look_is_counted():
    async def go():
        calls, heard = [], []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=asker({"claude": (0, ""), "doubleword": (0, "")}, calls))
        stage.on(heard.append)
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1, regions=()))
        await pipe.keep(frame(2))
        await settle_down(stage)
        await stage.close()
        return len(calls), heard, stage.counts["unanswered"], stage.counts["frames"]
    asks, heard, unanswered, frames = run(go())
    assert asks == 2 and heard == [] and unanswered == 1 and frames == 1     # primary empty -> second asked -> also empty


def test_the_look_bounds_are_refused_when_a_path_or_word_is_missing():
    whole = dict(role="understand", instruction="i", question="q", max_tokens=160, answer_timeout_s=6,
                 first_token_timeout_s=3, primary={"via": "claude", "job": "a"}, second={"via": "doubleword", "job": "b"})
    assert engine.look(whole).max_tokens == 160
    for bad in ({"question": ""}, {"primary": {"via": "mind", "job": "a"}}, {"second": {"via": "claude"}},
                {"max_tokens": 0}):
        with pytest.raises(ValueError):
            engine.look({**whole, **bad})


def test_the_shipped_policy_gives_every_bound_and_ships_shut():
    b = engine.bounds()
    assert b.look.primary["via"] == "claude" and b.look.second["via"] == "doubleword"
    assert engine.terms_verified() is False
    from backend.core.frame_gate import profile_of
    assert profile_of(engine.CALLER)[0] == "strict_sent"


def test_sight_is_declared_to_the_screen_gate_by_its_own_name_and_gets_every_check():
    """An unnamed caller gets the default, which is strict too: the resolved rule alone would
    still hold with the policy's ``callers`` line deleted. The name itself must be there."""
    from backend.core import frame_gate
    gate = frame_gate._gate()
    assert engine.CALLER == "sight_understand" and engine.CALLER in gate.callers     # never the default
    assert gate.callers[engine.CALLER] == frame_gate.profile_of(engine.CALLER)[0] == "strict_sent"


def test_a_path_that_raises_or_hangs_is_an_answer_never_an_exception(monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("socket closed")

    async def hang(*a, **k):
        await asyncio.sleep(10)
    monkeypatch.setitem(engine.VIA, "claude", boom)
    failed = run(engine.ask_path({"via": "claude", "job": "x"}, lanes.Asked("r", "i", "q", (b"j",), 10), LOOK))
    assert failed.outcome and failed.outcome != "ok" and "total_ms" in failed.stages
    monkeypatch.setitem(engine.VIA, "claude", hang)
    quick = engine.Look(**{**LOOK.__dict__, "answer_timeout_s": 0.05})
    late = run(engine.ask_path({"via": "claude", "job": "x"}, lanes.Asked("r", "i", "q", (b"j",), 10), quick))
    assert late.outcome == "timeout"


def test_a_stage_without_its_pipeline_cannot_prove_the_picture_held_still_and_sends_nothing():
    async def go():
        calls = []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        stage.seen(frame(1))
        await settle_down(stage)
        await stage.close()
        return calls, stage.counts["refused"], stage.counts["refused_stream_unreadable"]
    assert run(go()) == ([], 1, 1)


def after_one_change(target, *frames):
    """What a stage asked and counted once each of *frames* was seen in turn; *target* gets the pipeline."""
    async def go():
        calls = []
        stage = engine.Understand(target, bounds(), spent=Ledger(),
                                  ask=asker({"claude": (0, "x"), "doubleword": (0, "x")}, calls))
        target.pipe = Pipeline()
        stage.attach(target.pipe)
        for one in frames:
            await target.pipe.keep(one)
            await settle_down(stage)
        await stage.close()
        return calls, stage.counts
    return run(go())


def test_a_change_with_nothing_to_cut_is_neither_asked_about_nor_refused(caplog):
    calls, counts = after_one_change(Target(), frame(1, regions=((5, 5, 5, 9),)))
    assert calls == [] and counts["refused"] == 0 and not [r for r in caplog.records if r.exc_info]


def test_a_stream_that_ends_while_the_crops_are_checked_sends_nothing():
    def ended(read):
        if read == 2:
            target.pipe.latest_frame = None
    target = Target(before_read=ended)
    calls, counts = after_one_change(target, frame(1))
    assert calls == [] and counts["toctou_retries"] == 1 and counts["refused_stream_unreadable"] == 1


def test_every_refusal_is_counted_under_its_reason():
    calls, counts = after_one_change(Target(secure=True), frame(1), frame(2))
    assert calls == [] and counts["refused"] == counts["refused_secure_text_field"] == 2


def test_drained_is_the_stages_own_word_and_halt_stops_everything():
    async def go():
        calls = []
        stage = engine.Understand(Target(), bounds(), spent=Ledger(), ask=asker({"claude": (10, "slow"), "doubleword": (10, "")},
                                                                calls))
        assert await stage.drained(0.01)                     # nothing seen: quiet
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        busy = await stage.drained(0.05)                     # a look in flight: not quiet
        stage._settle.reset()
        await pipe.keep(frame(3))                            # a change waiting behind it
        stage.halt()
        await stage.close()
        quiet = await stage.drained(0.05)
        stage.seen(frame(2))                                 # after halt nothing more is asked
        await asyncio.sleep(0.05)
        return busy, quiet, len(calls), stage._pending.frame
    assert run(go()) == (False, True, 1, None)


def test_every_look_however_it_ends_is_followed_by_a_reading_of_the_ledger():
    async def go():
        calls, ledger = [], Ledger()
        stage = engine.Understand(Target(), bounds(), spent=ledger,
                                  ask=asker({"claude": (0.2, "said"), "doubleword": (5, "")}, calls, ledger))
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await asyncio.sleep(0.05)
        stage._settle.reset()
        await pipe.keep(frame(2))                            # waits for the first look, then is asked
        await settle_down(stage)
        await stage.close()
        return ledger.reads, stage.counts["cancelled"], stage._spend._total
    reads, cancelled, total = run(go())
    assert cancelled == 0 and reads == 2 and total == pytest.approx(0.0002)


def test_a_ledger_that_cannot_be_read_spaces_the_looks_at_most():
    async def go():
        calls = []

        async def broken():
            raise OSError("database is locked")
        stage = engine.Understand(Target(), bounds(), spent=broken,
                                  ask=asker({"claude": (0, "said"), "doubleword": (0, "")}, calls))
        stage.seen(frame(1))
        pipe = Pipeline()
        stage.attach(pipe)
        await pipe.keep(frame(1))
        await settle_down(stage)
        pressure = stage._spend.read(stage._clock())
        await stage.close()
        return pressure
    assert run(go()) == 1.0


def test_a_primary_that_timed_out_still_teaches_its_tail_and_a_refusal_does_not():
    async def go():
        clock = Clock(0.0)
        h = hedge.Hedge(HEDGE, clock)

        async def timed_out():
            clock.at = 6.0                                   # its answer_timeout_s ran out
            return answer("", "timeout")
        await h.ask(timed_out, lambda: asyncio.sleep(0, answer("dw")))
        learned = (h.tail.count, h.tail.value())
        await h.ask(lambda: asyncio.sleep(0, answer("", "auth")), lambda: asyncio.sleep(0, answer("dw")))
        return learned, h.tail.count
    assert run(go()) == ((1, 6.0), 1)


def test_no_picture_to_send_ends_the_look_without_a_fault(monkeypatch, caplog):
    async def none(_stream):
        raise outgoing_picture.NoPicture("screen_changed")
    monkeypatch.setattr(outgoing_picture, "of", none)
    calls, counts = after_one_change(Target(), frame(1))
    assert calls == [] and counts["refused_screen_changed"] == 1 and not [r for r in caplog.records if r.exc_info]


def test_a_windows_picture_is_the_one_way_outs(monkeypatch):
    async def of(stream):
        return ("painted", stream)
    monkeypatch.setattr(outgoing_picture, "of", of)
    window = engine.WindowTarget(1, 2, "com.apple.TextEdit", 1.0)
    assert run(window.picture("stream")) == ("painted", "stream")
