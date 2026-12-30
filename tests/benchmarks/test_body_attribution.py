"""The body benchmark's memory attribution: what a turn leaves behind, by kind of turn, and what holds it."""
from __future__ import annotations

import pytest

from backend.core import measured_run, policy_file
from scripts.benchmarks.body import attribution, figures

BOUNDS = {"after_boot_s": 100.0, "max_mb_per_turn_steady_state": 2.0, "min_turns": 4}
TOPS = {"top_types": 5, "top_stacks": 5}


def _sample(t, kernel):
    return {"kind": "sample", "t": float(t), "procs": [{"role": "kernel", "footprint_mb": float(kernel)},
                                                        {"role": "audiod", "footprint_mb": 150.0}]}


def _leaky(per_turn, turns=10, began=1000.0, every=30.0):
    """Samples every 5 s of a kernel that keeps *per_turn* MB at each turn; the turns' start times."""
    whens = [began + 200.0 + every * n for n in range(turns)]
    samples = [_sample(t, 2000.0 + per_turn * sum(1 for w in whens if w + 5.0 <= t))
               for t in range(int(began), int(whens[-1] + every) + 1, 5)]
    return samples, whens


# ---------------------------------------------------------------- the permanent gate
def test_a_kernel_that_keeps_memory_every_turn_is_over_the_bound():
    samples, whens = _leaky(20.0)
    found = attribution.steady_state(samples, whens, 1000.0, BOUNDS)
    assert found == {"turns": 10, "mb_per_turn": 20.0, "limit": 2.0, "needed": 4, "over": True}
    assert "20.0 MB a turn over 10 turns (limit 2.0)  ** OVER **" in attribution.said_steady(found)


def test_a_kernel_that_keeps_nothing_is_within_it():
    samples, whens = _leaky(0.0)
    found = attribution.steady_state(samples, whens, 1000.0, BOUNDS)
    assert found["mb_per_turn"] == 0.0 and not found["over"] and "OVER" not in attribution.said_steady(found)


def test_exactly_the_bound_is_not_over_it():
    samples, whens = _leaky(2.0)
    assert not attribution.steady_state(samples, whens, 1000.0, BOUNDS)["over"]


def test_turns_during_the_boot_are_not_counted():
    samples, whens = _leaky(20.0)
    early = [1000.0 + 99.0, *whens]                                   # one turn before the boot was over
    assert attribution.steady_state(samples, early, 1000.0, BOUNDS)["turns"] == 10


def test_a_turn_at_the_very_end_of_the_boot_is_counted():
    samples, whens = _leaky(20.0)
    at_the_bound = [1000.0 + BOUNDS["after_boot_s"], *whens]
    assert attribution.steady_state(samples, at_the_bound, 1000.0, BOUNDS)["turns"] == 11


def test_a_sample_taken_as_a_turn_began_is_that_turns():
    # Each turn's only sample before the next one is the one taken the second it began.
    samples = [_sample(t, 2000.0 + n) for n, t in enumerate((1210, 1220, 1230, 1240))]
    found = attribution.steady_state(samples, [1210.0, 1220.0, 1230.0, 1240.0], 1000.0, BOUNDS)
    assert (found["turns"], found["mb_per_turn"]) == (4, 1.0)


def test_a_figure_that_rounds_to_nothing_is_never_minus_zero():
    assert str(attribution._rounded(-0.04)) == "0.0" and str(attribution._rounded(0.04)) == "0.0"
    assert attribution._rounded(None) is None and attribution._rounded(-0.06) == -0.1


def test_a_block_that_took_no_time_has_no_figure_a_minute():
    rows = [_deep("voice", 5, 2000), _deep("sight", 5, 2010)]
    assert [(b["block"], b["minutes"], b["held_mb"], b["mb_per_minute"]) for b in attribution.blocks(rows)] == [
        ("voice", 0.0, 10.0, None)]


def test_too_few_turns_say_nothing_and_say_why():
    samples, whens = _leaky(20.0, turns=3)
    found = attribution.steady_state(samples, whens, 1000.0, BOUNDS)
    assert found["mb_per_turn"] is None and not found["over"]
    assert "only 3 turns after the boot (4 needed)" in attribution.said_steady(found)


def test_a_turn_is_weighed_by_what_the_kernel_held_just_before_the_next_one():
    samples = [_sample(t, mb) for t, mb in ((1200, 2000), (1204, 2900), (1209, 2010), (1210, 2950), (1215, 2500),
                                             (1219, 2020), (1225, 2030), (1235, 2040), (1245, 2050))]
    found = attribution.steady_state(samples, [1200.0, 1210.0, 1220.0, 1230.0, 1240.0], 1000.0, BOUNDS)
    assert found["mb_per_turn"] == 10.0                               # 2010, 2020, 2030, 2040, 2050: the spikes passed


def test_a_turn_no_sample_was_taken_after_is_not_weighed():
    samples, whens = _leaky(20.0)
    late = [*whens, max(s["t"] for s in samples) + 1.0]                # began after the last sample
    assert attribution.steady_state(samples, late, 1000.0, BOUNDS)["turns"] == 10


def test_exactly_as_many_turns_as_needed_is_enough():
    samples, whens = _leaky(20.0, turns=4)
    assert attribution.steady_state(samples, whens, 1000.0, BOUNDS)["mb_per_turn"] == 20.0


def test_the_slope_is_least_squares_and_needs_three_points():
    assert figures.slope([(0, 1.0), (1, 3.0), (2, 5.0)]) == 2.0
    assert figures.slope([(0, 1.0), (1, 3.0)]) is None and figures.slope([(1, 1.0), (1, 2.0), (1, 3.0)]) is None


# ---------------------------------------------------------------- the attribution run
def _reading(footprint):
    return {"footprint_mb": footprint, "compressed_mb": 0.0}


def _turn(n, phase, footprint, stages, traced=False):
    return {"kind": "turn", "t": float(n * 10), "n": n, "phase": phase, "stages": stages, **_reading(footprint), "traced": traced}


def _deep(phase, t, footprint, py=0.0, rest=0.0, garbage=0.0, **more):
    return {"kind": "deep", "why": f"phase {phase}", "t": float(t), "n": 0, "phase": phase, "turns": 4, "settled": True,
            "before": _reading(footprint + garbage), "after": _reading(footprint), "collected": 5, "traced": False,
            "held_mb": None if None in (py, rest) else py + rest, "python_mb": py, "native_mb": rest, "escalated": False,
            "types": {}, "grown": {}, "retainers": {}, "native": {}, "holders": {}, "cost_ms": 900, **more}


def _run():
    """voice: 15 MB a turn of Python, traced for two turns. sight: 50 MB a turn, native. idle: nothing in three minutes."""
    rows = [{"kind": "armed", "t": 0.0}, _deep("voice", 0, 2000, py=None, rest=None,
                                               native={"ndarray": {"count": 2, "mb": 40.0}})]
    rows += [_turn(n, "voice", 2000 + 15 * n, ["brain.fast"], traced=n > 2) for n in range(1, 5)]
    rows += [{"kind": "trace", "t": 22.0, "phase": "voice", "state": "opened", "turns": 0, "frame_depth": 4,
              "tier_b_tripped": False, "why": "", "stall_ms": 0, "overhead_ms": 0, "post_ms": 0},
             {"kind": "trace", "t": 49.0, "phase": "voice", "state": "closed", "turns": 2, "frame_depth": 4,
              "tier_b_tripped": False, "why": "", "stall_ms": 12, "overhead_ms": 90, "post_ms": 810}]
    rows += [_deep("sight", 50, 2060, py=58.0, rest=2.0, traced=True,
                   types={"cache.Entry": 400, "dict": 90}, grown={"types": {"cache.Entry": 400, "dict": 90}},
                   retainers={"module cache._SEEN -> dict[400] -> cache.Entry": 3, "module cache._SEEN -> dict (+400)": 1},
                   growing=[{"held by": "module cache._SEEN -> dict", "grew": 400, "looks": 2, "mb": 1.25},
                            {"held by": "module asr._WORDS -> dict", "grew": 64, "looks": 2, "mb": 3.0}],
                   stacks=[{"mb": 58.0, "blocks": 400, "stack": "backend/cache.py:10 < backend/voice.py:7"}])]
    rows += [_turn(4 + n, "sight", 2060 + 50 * n, ["brain.fast", "vision.chat"]) for n in range(1, 5)]
    rows += [_deep("idle", 100, 2260, py=1.0, rest=199.0, garbage=30.0, escalated=True,
                   types={"cache.Entry": 10, "frames.Frame": 4}, grown={"types": {"cache.Entry": 10, "frames.Frame": 4}},
                   retainers={"module cache._SEEN -> dict[410] -> cache.Entry": 1,
                              "module sight._RING -> list[4] -> frames.Frame": 3},
                   native={"ndarray": {"count": 8, "mb": 190.0}}, holders={"frames.Frame": 199 * 1024 * 1024},
                   growing=[{"held by": "module cache._SEEN -> dict", "grew": 10, "looks": 3, "mb": 0.03}],
                   stacks=[{"mb": 2.0, "blocks": 10, "stack": "backend/cache.py:10 < backend/voice.py:7"}],
                   regions={"iosurface": {"mb": 150.0, "count": 6}, "malloc_large": {"mb": 49.0, "count": 2}},
                   tier_b="the breaker ended a window earlier in this run")]
    rows += [_deep("end", 280, 2261, py=0.0, rest=1.0, native={"ndarray": {"count": 8, "mb": 190.0}},
                   tier_b="the block kept no more than tier_b.trigger_mb_per_turn = 2.0 MB a turn")]
    return rows


def test_each_block_has_its_own_figure_split_into_what_python_holds_and_the_rest():
    voice, sight, idle = attribution.blocks(_run())
    assert voice == {"block": "voice", "turns": 4, "minutes": 0.8, "held_mb": 60.0, "python_mb": 58.0, "native_mb": 2.0,
                     "mb_per_turn": 15.0, "mb_per_minute": 72.0}
    assert (sight["mb_per_turn"], sight["python_mb"], sight["native_mb"], sight["held_mb"]) == (50.0, 1.0, 199.0, 200.0)
    assert (idle["turns"], idle["minutes"], idle["held_mb"], idle["mb_per_turn"], idle["mb_per_minute"]) == (0, 3.0, 1.0, None, 0.3)


def test_a_block_is_what_every_look_that_closed_inside_it_found():
    rows = _run()
    between = {**_deep("voice", 25, 2030, py=20.0, rest=1.0), "why": "turn 3 of the phase"}
    found = attribution.blocks([*rows[:4], between, *rows[4:]])
    assert len(found) == 3 and found[0]["held_mb"] == 60.0             # a look between two marks does not split a block
    assert (found[0]["python_mb"], found[0]["native_mb"]) == (78.0, 3.0)   # and what it found is the block's too
    assert (found[1]["python_mb"], found[1]["native_mb"]) == (1.0, 199.0)  # the look that opens a block is not in it


def test_a_block_whose_looks_say_nothing_says_nothing():
    rows = [_deep("voice", 0, 2000, py=None, rest=None), _deep("end", 60, 2010, py=None, rest=None)]
    assert (attribution.blocks(rows)[0]["python_mb"], attribution.blocks(rows)[0]["native_mb"]) == (None, None)


def test_what_a_turn_leaves_is_told_by_the_stages_it_ran_beside_the_turns_that_did_not():
    found = {row["stage"]: row for row in attribution.by_stage(_run(), 10)}
    assert found["vision.chat"] == {"stage": "vision.chat", "turns": 4, "mb_per_turn": 50.0, "without": 15.0, "all_mb": 200.0}
    assert found["brain.fast"] == {"stage": "brain.fast", "turns": 7, "mb_per_turn": 50.0, "without": None, "all_mb": 245.0}
    assert [row["stage"] for row in attribution.by_stage(_run(), 10)] == ["vision.chat", "brain.fast"]
    assert [row["stage"] for row in attribution.by_stage(_run(), 1)] == ["vision.chat"]


def test_the_stage_with_the_widest_gap_is_told_first_and_one_every_turn_ran_last():
    left = {"screen.capture": 30, "memory_recall": 10}
    ran = [None, "screen.capture", None, "memory_recall", None, "screen.capture", None, "memory_recall", None]
    rows, footprint = [], 2000
    for n, stage in enumerate(ran, 1):
        footprint += left.get(stage, 0)
        rows.append(_turn(n, "voice", footprint, ["brain.fast", stage] if stage else ["brain.fast"]))
    found = attribution.by_stage(rows, 10)
    assert [(row["stage"], row["mb_per_turn"], row["without"]) for row in found] == [
        ("screen.capture", 30.0, 0.0), ("memory_recall", 10.0, 0.0), ("brain.fast", 5.0, None)]
    assert found[-1]["turns"] == 8                                    # every turn but the first, which has none before it


def test_a_turn_the_os_could_not_weigh_is_left_out_of_the_stages():
    rows = [_turn(1, "voice", 2000, ["a"]), _turn(2, "voice", None, ["a", "b"]), _turn(3, "voice", 2040, ["a"])]
    assert attribution.by_stage(rows, 10) == []                        # neither change is known


def test_what_survived_what_grew_and_who_holds_it_are_added_up_over_the_looks():
    rows = _run()
    assert attribution.survivors(rows, 2) == [{"type": "cache.Entry", "survived": 410}, {"type": "dict", "survived": 90}]
    assert attribution.grown_types(rows, 2) == [{"type": "cache.Entry", "grew": 410}, {"type": "dict", "grew": 90}]
    assert attribution.holders(rows, 5) == [
        {"seen": 4, "held by": "module cache._SEEN -> dict[...] -> cache.Entry"},
        {"seen": 3, "held by": "module sight._RING -> list[...] -> frames.Frame"},
        {"seen": 1, "held by": "module cache._SEEN -> dict (+400)"}]
    assert len(attribution.holders(rows, 1)) == 1 and len(attribution.survivors(rows, 9)) == 3
    assert attribution.stacks(rows, 5) == [{"mb": 60.0, "allocated at": "backend/cache.py:10 < backend/voice.py:7"}]


def test_the_containers_that_kept_growing_are_told_by_their_longest_run_then_by_what_they_gained():
    rows = _run()
    assert attribution.growing(rows, 5) == [
        {"looks": 3, "grew": 410, "about_mb": 1.3, "held by": "module cache._SEEN -> dict"},
        {"looks": 2, "grew": 64, "about_mb": 3.0, "held by": "module asr._WORDS -> dict"}]
    assert [one["held by"] for one in attribution.growing(rows, 1)] == ["module cache._SEEN -> dict"]
    more = {**_deep("x", 300, 2300), "growing": [{"held by": "module big._ALL -> list[90]", "grew": 5, "looks": 3, "mb": 9.0},
                                                  {"held by": "module big._ALL -> list[95]", "grew": 5, "looks": 2, "mb": 1.0}]}
    found = attribution.growing([*rows, more], 5)                       # same run: the heavier first; one holder, one row
    assert [(one["held by"], one["looks"], one["grew"], one["about_mb"]) for one in found][:2] == [
        ("module big._ALL -> list[...]", 3, 10, 10.0), ("module cache._SEEN -> dict", 3, 410, 1.3)]
    assert attribution.growing([_deep("voice", 0, 2000)], 5) == []      # a look that says nothing of it


def test_native_buffers_are_the_last_look_beside_the_first():
    assert attribution.natives(_run()) == [{"kind": "ndarray", "count": 8, "mb": 190.0, "grew_mb": 150.0}]
    assert attribution.natives([]) == []


def test_the_regions_that_grew_are_added_up_over_the_looks_that_wrote_them():
    rows = _run()
    again = _deep("later", 300, 2300, rest=39.0, escalated=True,
                  regions={"malloc_large": {"mb": 120.0, "count": 1}, "sqlite": {"mb": 4.0, "count": 1}})
    assert attribution.regions(rows, 5) == [{"region": "iosurface", "grew_mb": 150.0, "more_regions": 6},
                                            {"region": "malloc_large", "grew_mb": 49.0, "more_regions": 2}]
    assert attribution.regions([*rows, again], 2) == [{"region": "malloc_large", "grew_mb": 169.0, "more_regions": 3},
                                                      {"region": "iosurface", "grew_mb": 150.0, "more_regions": 6}]
    assert attribution.regions([_deep("voice", 0, 2000)], 5) == []     # a look that did not escalate writes none


def test_each_window_of_the_tracer_is_told_as_it_ended_and_a_trip_says_why():
    rows = _run()
    assert attribution.windows(rows) == [{"phase": "voice", "turns": 2, "frames": 4, "ended": "closed", "stall_ms": 12,
                                          "overhead_ms": 90, "post_ms": 810, "why": ""}]
    tripped = {"kind": "trace", "t": 90.0, "phase": "sight", "state": "tripped", "turns": 1, "frame_depth": 4,
               "tier_b_tripped": True, "why": "the event loop was away 612 ms (tier_b.max_stall_ms = 500)",
               "stall_ms": 612, "overhead_ms": 0, "post_ms": 0}
    found = attribution.windows([*rows, tripped])
    assert [(row["ended"], row["phase"]) for row in found] == [("closed", "voice"), ("tripped", "sight")]
    assert "tripped" in attribution.text([*rows, tripped], TOPS) and "away 612 ms" in attribution.text([*rows, tripped], TOPS)


def test_why_the_tracer_stayed_off_is_counted_by_reason_the_most_often_first():
    rows = _run()
    quiet = "the block kept no more than tier_b.trigger_mb_per_turn = 2.0 MB a turn"
    more = [{**_deep("x", 400 + n, 2300), "tier_b": quiet} for n in range(2)]
    assert attribution.refusals([*rows, *more]) == [
        {"looks": 3, "the tracer stayed off because": quiet},
        {"looks": 1, "the tracer stayed off because": "the breaker ended a window earlier in this run"}]
    assert attribution.refusals([_deep("voice", 0, 2000), {**_deep("v", 1, 2000), "tier_b": ""}]) == []   # it opened, or was not asked


def test_garbage_is_told_apart_from_what_is_held_and_the_instruments_cost_is_said():
    assert attribution.collections(_run()) == {"looks": 4, "freed_mb": 30.0, "largest_mb": 30.0, "cost_s": 3.6,
                                               "traced_turns": 2, "errors": 0}
    grew = {**_deep("voice", 0, 2000), "before": _reading(1990.0)}     # the footprint rose across a look: nothing was freed
    blind = {**_deep("voice", 0, 2000), "before": _reading(None)}
    assert attribution.collections([grew, blind])["freed_mb"] == 0.0


def test_the_whole_thing_is_told_in_tables_and_a_run_without_it_adds_nothing():
    said = attribution.text(_run(), TOPS)
    for expected in ("What each block left behind", "voice", "15.0", "What a turn leaves, by the stages it ran", "vision.chat",
                     "What survived a look", "cache.Entry", "module cache._SEEN -> dict[...] -> cache.Entry",
                     "module cache._SEEN -> dict (+400)", "backend/cache.py:10",
                     "Containers that kept growing, one settled look after another", "module asr._WORDS -> dict",
                     "stall_ms = the event loop's longest absence", "post_ms", "810",
                     "Memory regions that grew where most of what a block kept is not Python's", "iosurface", "ndarray",
                     "The tracer's windows (tier B;", "closed", "Why the tracer stayed off", "tier_b.trigger_mb_per_turn",
                     "collections freed 30.0 MB of garbage over 4 looks",
                     "the instrument: 3.6 s of looks; 2 of 8 turns ran with the tracer on"):
        assert expected in said, expected
    assert attribution.text([], TOPS) == "" and attribution.text([{"kind": "armed", "t": 0.0}], TOPS) == ""
    assert attribution.text([_turn(1, "voice", 2000, ["a"])], TOPS) != ""       # turns alone are told
    assert attribution.text([_deep("voice", 0, 2000)], TOPS) != ""              # and so is a look alone


def test_no_more_rows_are_told_than_the_policy_asks():
    said = attribution.text(_run(), {"top_types": 1, "top_stacks": 1})
    assert "frames.Frame" not in said.split("What survived a look")[1].split("Who holds them")[0]
    assert "malloc_large" not in said.split("Memory regions that grew")[1].split("The tracer's windows")[0]


def test_a_failed_look_is_counted_and_said():
    rows = [*_run(), {"kind": "error", "t": 300.0, "why": "ZeroDivisionError: division by zero"}]
    assert attribution.collections(rows)["errors"] == 1
    assert "1 look(s) failed: ZeroDivisionError" in attribution.text(rows, TOPS)
    assert "failed" not in attribution.text(_run(), TOPS)


def test_the_policy_declares_what_the_gate_and_the_tables_read():
    declared = policy_file.section(measured_run.SECTION)
    assert measured_run.positive(declared["memory"], "max_mb_per_turn_steady_state", "min_turns")
    assert declared["memory_attribution"]["enabled"] is False and "attribution" in declared["profiles"]
    assert measured_run.positive(declared["growth"], "after_boot_s", "min_minutes", "max_points", "settle_turns")
    assert measured_run.positive(declared["memory_attribution"], "top_types", "top_stacks", "native_trigger_mb_per_turn")


def test_the_attribution_profile_is_one_block_for_each_kind_of_turn_then_time_to_write():
    from scripts.benchmarks.body import guide

    phases = guide.phases("attribution")
    names = [phase["phase"] for phase in phases]
    assert names[0] == "boot" and names[-1] == "wrap_up" and len(set(names)) == len(names)
    assert {"voice", "sight", "idle"} <= set(names) and 15 <= sum(p["seconds"] for p in phases) / 60 <= 30
    assert [phase["phase"] for phase in phases if not phase["say"]] == ["boot", "settle", "idle", "wrap_up"]


def test_every_phase_with_lines_is_long_enough_for_the_tracer_to_open_and_close_inside_it():
    # A window opens after the first look that closes a settled block of a phase and lasts max_turns more
    # turns; a phase with fewer lines than that can never be traced, however much it leaks. Whoever edits
    # the lines, deep_every_turns or tier_b: this holds them together.
    from backend.core import memory_attribution, memory_tier_b
    from scripts.benchmarks.body import guide

    cfg = memory_attribution.parse(measured_run.section(memory_attribution.SECTION))
    needed = memory_tier_b.turns_needed(cfg.tier_b, cfg.deep_every_turns)
    assert needed == 8 and cfg.profiles                                 # the shipped values, said once
    for profile in sorted(cfg.profiles):
        spoken = {phase["phase"]: len(phase["say"]) for phase in guide.phases(profile) if phase["say"]}
        assert spoken and {name: lines for name, lines in spoken.items() if lines < needed} == {}, (profile, needed)


def test_a_line_of_the_attribution_profile_has_as_long_as_it_had():
    from scripts.benchmarks.body import guide

    each = {phase["phase"]: phase["seconds"] / len(phase["say"]) for phase in guide.phases("attribution") if phase["say"]}
    assert each == {"voice": 30.0, "sight": 40.0, "web_and_apps": 50.0, "voice_again": 37.5}
