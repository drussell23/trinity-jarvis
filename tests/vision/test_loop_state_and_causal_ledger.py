"""Batch 0b-2b part 2b-2: the vision loop's judgement of progress
(backend/vision/loop_state.py) and its record of what a task has done
(backend/vision/causal_ledger.py).

Pictures are drawn here with PIL; nothing reaches the desktop or a provider.
"""
from __future__ import annotations

import asyncio
import base64
import io

import pytest

from backend.vision import causal_ledger as cl
from backend.vision import loop_state as ls

SETTINGS = {"stall_repeats": 3, "cycle_repeats": 2, "frame_grid": [33, 32], "same_frame_max_fraction": 0.005,
            "menu_bar_fallback_pt": 37, "busy_settle_max_s": 2.0, "busy_poll_first_s": 0.01,
            "settle_max_s": 0.5}
EFFECTS = {"read_only_actions": ["screenshot", "wait", "scroll"],
           "side_effect_keys": ["return", "cmd+return", "cmd+w"],
           "side_effect_words": ["send", "delete", "buy"],
           # a failed step's retries (tests/core/test_hands_failure_breaker.py): generous here
           "max_failed_attempts": 5, "max_failures": 50}


def picture(draw, size=(640, 400)):
    from PIL import Image, ImageDraw
    image = Image.new("RGB", size, (235, 235, 235))
    draw(ImageDraw.Draw(image))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


def page(title_box=(100, 100, 400, 140), clock="12:00", caret=False, extra=None):
    def draw(d):
        d.rectangle((0, 0, 640, 18), fill=(200, 200, 200))
        d.text((560, 2), clock, fill=(0, 0, 0))                       # the menu-bar clock
        d.rectangle(title_box, fill=(30, 60, 200))
        d.rectangle((100, 200, 500, 230), outline=(0, 0, 0))           # a field
        if caret:
            d.line((110, 204, 110, 226), fill=(0, 0, 0))               # its blinking caret
        if extra:
            d.rectangle(extra, fill=(200, 30, 30))
    return picture(draw)


WINDOW = [{"pid": 7, "window_id": 1, "layer": 0, "alpha": 1.0, "frame": [0, 0, 640, 400]}]


def sig(png, view=None):
    return asyncio.run(ls.signature(png, seen=WINDOW, scale=(1.0, 1.0), size=(640, 400), view=view,
                                    settings=SETTINGS))


# ------------------------------------------------------------------ one screen's state
def test_a_ticking_menu_bar_clock_and_a_blinking_caret_are_the_same_screen(monkeypatch):
    monkeypatch.setattr(ls, "menu_bar_points", lambda fallback: 18.0)
    a, b, c = sig(page(clock="12:00")), sig(page(clock="12:01")), sig(page(caret=True))
    assert ls.same(a, b, 0.005) is True and ls.same(a, c, 0.005) is True


def test_something_new_in_the_window_is_a_different_screen(monkeypatch):
    monkeypatch.setattr(ls, "menu_bar_points", lambda fallback: 18.0)
    assert ls.same(sig(page()), sig(page(extra=(300, 260, 600, 380))), 0.005) is False


def test_only_the_target_window_is_compared():
    """What happens in another window (behind, or beside) is not the task's."""
    elsewhere = [{"layer": 0, "alpha": 1.0, "frame": [0, 0, 320, 400]}]
    one = asyncio.run(ls.signature(page(), seen=elsewhere, scale=(1.0, 1.0), size=(640, 400), view=None,
                                   settings=SETTINGS))
    two = asyncio.run(ls.signature(page(extra=(400, 260, 600, 380)), seen=elsewhere, scale=(1.0, 1.0),
                                   size=(640, 400), view=None, settings=SETTINGS))
    assert ls.same(one, two, 0.005) is True


def test_the_crop_maps_points_to_pixels_and_leaves_out_the_menu_bar():
    window = {"layer": 0, "alpha": 1, "frame": [100, 0, 400, 300]}
    assert ls.crop_box(window, (2.0, 2.0), (1280, 800), 37) == (50, 18, 250, 150)
    assert ls.crop_box(None, (1.0, 1.0), (640, 400), 37) is None
    assert ls.target_window([{"layer": 25, "alpha": 1, "frame": [0, 0, 10, 10]},
                             {"layer": 0, "alpha": 0, "frame": [0, 0, 10, 10]},
                             {"layer": 0, "alpha": 1, "frame": [5, 5, 50, 50]}])["frame"] == [5, 5, 50, 50]


def test_one_more_character_typed_is_told_apart_by_structure_and_never_by_its_words():
    view = {"ok": True, "window": "New message", "url": "https://mail.example.com/compose?draft=1",
            "elements": [{"id": "e1", "kind": "text field", "focused": True, "value": "hello", "frame": [1, 2, 3, 4],
                          "can": ["set"]}, {"id": "e2", "kind": "button", "label": "Send", "can": ["press"]}]}
    longer = {**view, "elements": [{**view["elements"][0], "value": "hello!"}, view["elements"][1]]}
    secret = {**view, "elements": [{**view["elements"][0], "value": "12345"}, view["elements"][1]]}
    assert ls.ax_fingerprint(view) != ls.ax_fingerprint(longer)
    assert ls.ax_fingerprint(view) == ls.ax_fingerprint(secret)            # same length: words are not in it
    other_page = {**view, "url": "https://mail.example.com/inbox"}
    assert ls.ax_fingerprint(view) == ls.ax_fingerprint(other_page)        # the origin, not the path
    assert ls.ax_fingerprint({"ok": False}) == "" and ls.ax_fingerprint(None) == ""


def test_unknown_is_never_taken_for_the_same_screen():
    assert ls.same(ls.Signature(None), ls.Signature(None), 0.02) is None
    assert ls.same(None, ls.Signature(1, 64), 0.02) is None
    assert ls.same(ls.Signature(1, 64, "a"), ls.Signature(1, 64, "b"), 0.02) is False


# ------------------------------------------------------------------ progress
def states(*names):
    table = {n: ls.Signature(i * 0x5555_5555_5555_5555 & (2 ** 64 - 1) if i else 0, 64, n) for i, n in
             enumerate("ABCDEF")}
    return [table[n] for n in names]


def test_a_stall_is_seen_then_pivoted_once_then_halted():
    progress = ls.Progress(SETTINGS)
    for state in states("A", "A"):
        progress.observe(state)
    assert progress.verdict().kind == ls.GO
    progress.observe(states("A")[0])
    first = progress.verdict()
    assert (first.kind, first.pattern) == (ls.PIVOT, ls.STALLED) and "NOT PROGRESSING" in first.why
    progress.observe(states("A")[0])
    final = progress.verdict()
    assert final.kind == ls.HALT and final.why.startswith(ls.LOOP_STAGNATED)


def test_a_ping_pong_between_two_screens_is_a_cycle():
    progress = ls.Progress(SETTINGS)
    for state in states("A", "B", "A"):
        progress.observe(state)
    assert progress.pattern() == ""
    progress.observe(states("B")[0])
    assert progress.pattern() == ls.CYCLING and progress.verdict().kind == ls.PIVOT


def test_a_step_that_changed_nothing_blocks_that_way_and_the_pivot_names_the_others():
    progress = ls.Progress(SETTINGS)
    a = states("A")[0]
    assert progress.after_step(target="Send", modality=ls.POINTER, before=a, after=a) is False
    verdict = progress.verdict()
    assert verdict.kind == ls.PIVOT and "by pointer changed nothing" in verdict.why
    assert "ax_press, keyboard" in verdict.why and progress.remaining("send") == [ls.AX_PRESS, ls.KEYBOARD]
    progress.after_step(target="Send", modality=ls.AX_PRESS, before=a, after=a)
    assert progress.verdict().kind == ls.HALT


def test_a_click_the_actuator_says_may_have_been_ignored_counts_as_no_effect_unless_the_screen_moved():
    progress = ls.Progress(SETTINGS)
    a, b = states("A", "B")
    said = "posted to an app in the background, which may ignore it: look again before relying on it"
    assert progress.after_step(target="OK", modality=ls.POINTER, before=a, after=None, said=said) is False
    assert progress.after_step(target="OK", modality=ls.POINTER, before=a, after=b, said=said) is True


def test_real_progress_earns_a_later_stall_its_own_pivot():
    progress = ls.Progress(SETTINGS)
    a, b = states("A", "B")
    progress.after_step(target="x", modality=ls.POINTER, before=a, after=a)
    assert progress.verdict().kind == ls.PIVOT
    progress.observe(a)
    assert progress.after_step(target="x", modality=ls.KEYBOARD, before=a, after=b) is True
    assert progress.verdict().kind == ls.GO and not progress.pivot_offered


def test_a_busy_page_is_waited_on_once_and_the_wait_ends_on_evidence():
    looks = iter([ls.Signature(1, 64, "a", busy=True), ls.Signature(1, 64, "a", busy=False)])

    async def read():
        return next(looks)
    settled = asyncio.run(ls.settle_while_busy(read, ls.Signature(1, 64, "a", busy=True), SETTINGS))
    assert settled.busy is False
    idle = ls.Signature(1, 64, "a")
    assert asyncio.run(ls.settle_while_busy(read, idle, SETTINGS)) is idle            # not busy: no wait


def test_a_page_busy_for_ever_is_waited_on_only_as_long_as_the_policy_says():
    import time
    calls = []

    async def read():
        calls.append(1)
        return ls.Signature(1, 64, "a", busy=True)
    started = time.monotonic()
    asyncio.run(ls.settle_while_busy(read, ls.Signature(1, 64, "a", busy=True),
                                     {**SETTINGS, "busy_settle_max_s": 0.3}))
    assert time.monotonic() - started < 1.0 and 1 <= len(calls) <= 6                   # doubling pauses


def test_the_policy_names_every_threshold():
    found = ls.policy()
    assert set(SETTINGS) <= set(found)
    assert set(cl.effects_policy()) >= {"read_only_actions", "side_effect_keys", "side_effect_words"}


# ------------------------------------------------------------------ the causal ledger
def ledger():
    return cl.CausalLedger(0.02, EFFECTS)


@pytest.mark.parametrize("action,params,target,expected", [
    ("screenshot", {}, "", cl.READ_ONLY),
    ("scroll", {}, "list", cl.READ_ONLY),
    ("key", {"text": "Return"}, "", cl.SIDE_EFFECTING),
    ("key", {"text": "command+Return"}, "", cl.SIDE_EFFECTING),
    ("key", {"text": "tab"}, "", cl.REVERSIBLE),
    ("type", {"text": "hello"}, "message", cl.REVERSIBLE),
    ("type", {"text": "hello\n"}, "message", cl.SIDE_EFFECTING),
    ("left_click", {}, "Send button", cl.SIDE_EFFECTING),
    ("left_click", {}, "Sender list", cl.REVERSIBLE),                 # a word, not a substring
    ("left_click", {}, "Compose", cl.REVERSIBLE),
])
def test_what_an_action_does_to_the_world(action, params, target, expected):
    assert cl.effect_class(action, params, target, EFFECTS) == expected


def test_a_send_that_took_effect_is_never_done_again_while_the_screen_shows_its_result():
    book = ledger()
    a, b, c = states("A", "B", "C")
    step = book.begin(turn=1, action="left_click", params={}, target="Send", modality=ls.POINTER, pre=a)
    book.end(step, outcome="done", post=b)
    for now in (a, b):
        refusal = book.admit("left_click", {}, "Send", modality=ls.AX_PRESS, now=now)
        assert refusal and refusal.startswith("not done twice: s1")
    assert book.admit("left_click", {}, "Send", modality=ls.POINTER, now=c) is None   # something new to send
    assert "DONE FOR GOOD" in book.summary()


def test_a_send_whose_effect_cannot_be_told_is_not_retried_blind():
    book = ledger()
    step = book.begin(turn=1, action="key", params={"text": "return"}, target="", modality=ls.KEYBOARD, pre=None)
    book.end(step, outcome="done", post=None)
    assert book.admit("key", {"text": "Return"}, "", modality=ls.KEYBOARD, now=states("A")[0]).startswith(
        "not done again")


def test_a_send_that_changed_nothing_is_retried_only_another_way():
    book = ledger()
    a = states("A")[0]
    step = book.begin(turn=1, action="left_click", params={}, target="Send", modality=ls.POINTER, pre=a)
    book.end(step, outcome="done", post=a, said="may_be_ignored")
    assert book.admit("left_click", {}, "Send", modality=ls.POINTER, now=a).startswith("not retried the same way")
    assert book.admit("left_click", {}, "Send", modality=ls.AX_PRESS, now=a) is None


def test_a_late_effect_seen_now_counts_as_taken():
    """The click looked ignored, but the screen has since moved on and
    nothing else done explains it: it landed, and is not done again."""
    book = ledger()
    a, b = states("A", "B")
    step = book.begin(turn=1, action="left_click", params={}, target="Send", modality=ls.POINTER, pre=a)
    book.end(step, outcome="done", post=a)
    assert book.admit("left_click", {}, "Send", modality=ls.AX_PRESS, now=b).startswith("not done twice: s1 looked")


def test_a_change_a_later_step_explains_is_not_taken_for_the_sends():
    book = ledger()
    a, b = states("A", "B")
    send = book.begin(turn=1, action="left_click", params={}, target="Send", modality=ls.POINTER, pre=a)
    book.end(send, outcome="done", post=a)
    typed = book.begin(turn=2, action="type", params={"text": "x"}, target="field", modality=ls.KEYBOARD, pre=a)
    book.end(typed, outcome="done", post=b)
    assert book.admit("left_click", {}, "Send", modality=ls.POINTER, now=b) is None


def test_reversible_and_read_only_steps_that_took_effect_are_never_refused():
    book = ledger()
    a, b = states("A", "B")
    for _ in range(2):
        step = book.begin(turn=1, action="type", params={"text": "x"}, target="field", modality=ls.KEYBOARD, pre=a)
        book.end(step, outcome="done", post=b)
    assert book.admit("type", {"text": "x"}, "field", modality=ls.KEYBOARD, now=a) is None
    assert book.admit("screenshot", {}, "", modality=ls.POINTER, now=a) is None


def test_a_reversible_step_that_showed_nothing_is_not_retried_the_same_way_on_the_same_screen():
    """(tests/core/test_hands_failure_breaker.py: a failed step is never
    retried blind, whatever its effect.)"""
    book = ledger()
    a = states("A")[0]
    step = book.begin(turn=1, action="type", params={"text": "x"}, target="field", modality=ls.KEYBOARD, pre=a)
    book.end(step, outcome="done", post=a)
    assert book.admit("type", {"text": "x"}, "field", modality=ls.KEYBOARD, now=a).startswith(
        "not retried the same way")
    assert book.admit("type", {"text": "x"}, "field", modality=ls.AX_PRESS, now=a) is None


def test_a_failed_send_does_not_count_as_done():
    book = ledger()
    a = states("A")[0]
    step = book.begin(turn=1, action="left_click", params={}, target="Send", modality=ls.POINTER, pre=a)
    book.end(step, outcome="refused", post=a, said="window_drifted")
    assert book.admit("left_click", {}, "Send", modality=ls.POINTER, now=a) is None


def test_the_summary_says_what_was_done_and_never_the_words_typed():
    book = ledger()
    a, b = states("A", "B")
    step = book.begin(turn=2, action="type", params={"text": "my pin is 4321"}, target="To", modality=ls.KEYBOARD,
                      pre=a)
    book.end(step, outcome="done", post=b)
    text = book.summary()
    assert "4321" not in text and "my pin" not in text and "(14 characters)" in text
    assert "s1 (turn 2) type 'To'" in text and "the screen changed" in text
    assert all("4321" not in s.key for s in book.steps)


def test_a_few_differing_bits_are_the_same_screen_and_many_are_not():
    bits = 33 * 32 - 32                                  # 33 x 32 cells: 32 differences per row
    base = ls.Signature(0, bits, "")
    assert ls.same(base, ls.Signature(0b111, bits, ""), 0.005) is True          # 3 of 992
    assert ls.same(base, ls.Signature((1 << 12) - 1, bits, ""), 0.005) is False  # 12 of 992


def test_two_turns_alike_after_a_different_one_are_not_yet_a_stall():
    progress = ls.Progress(SETTINGS)
    for state in states("B", "A", "A"):
        progress.observe(state)
    assert progress.pattern() == ""


def test_one_screen_held_is_a_stall_and_never_a_cycle():
    progress = ls.Progress({**SETTINGS, "stall_repeats": 5})
    for state in states("A", "A", "A", "A"):
        progress.observe(state)
    assert progress.pattern() == ""


def test_a_small_control_toggled_is_a_different_screen_and_static_text_is_not():
    view = {"ok": True, "window": "Settings", "elements": [
        {"id": "e1", "kind": "checkbox", "label": "Dark mode", "can": ["press"], "value": "0"},
        {"id": "e2", "kind": "text", "label": "", "can": [], "value": "12:00"}]}
    ticked = {**view, "elements": [{**view["elements"][0], "value": "1"}, view["elements"][1]]}
    later = {**view, "elements": [view["elements"][0], {**view["elements"][1], "value": "12:01"}]}
    assert ls.ax_fingerprint(view) != ls.ax_fingerprint(ticked)
    assert ls.ax_fingerprint(view) == ls.ax_fingerprint(later)


# ------------------------------------------------------------------ what the user asked for twice
def repeats(cap=10):
    return cl.CausalLedger(0.005, {**EFFECTS, "max_declared_repeats": cap})


def press_return(book, pre, post, times=1):
    refusal = book.admit("key", {"text": "Return"}, "", modality=ls.KEYBOARD, now=pre, times=times)
    if refusal:
        return refusal
    step = book.begin(turn=1, action="key", params={"text": "Return"}, target="", modality=ls.KEYBOARD, pre=pre)
    book.end(step, outcome="done", post=post)
    return None


def test_press_return_twice_is_done_twice_and_never_a_third_time():
    book = repeats()
    a, b, c, d = states("A", "B", "C", "D")
    assert press_return(book, a, b, times=2) is None
    assert press_return(book, b, c, times=2) is None                  # the second, as asked
    assert press_return(book, c, d, times=2).startswith("not done twice")


def test_how_often_is_fixed_when_the_action_is_first_seen():
    book = repeats()
    a, b, c = states("A", "B", "C")
    assert press_return(book, a, b) is None                           # once, as first said
    assert press_return(book, b, c, times=5).startswith("not done twice")   # a later "5" does not raise it


def test_a_repeat_count_is_held_to_the_policys_bound():
    book = repeats(cap=2)
    a, b, c, d = states("A", "B", "C", "D")
    for pre, post in ((a, b), (b, c)):
        assert press_return(book, pre, post, times=50) is None
    assert press_return(book, c, d, times=50) is not None


def test_a_repeat_asked_for_is_still_never_blind():
    """One that changed nothing is not one of the two -- and is not tried the
    same way again either: the repeat count never overrides that rule."""
    book = repeats()
    a, = states("A")
    assert press_return(book, a, a, times=2) is None                  # did nothing
    assert press_return(book, a, a, times=2).startswith("not retried the same way")


def test_the_policy_bounds_repeats():
    assert int(cl.effects_policy()["max_declared_repeats"]) >= 1
