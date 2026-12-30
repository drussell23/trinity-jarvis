"""memory_attribution: what each block of turns kept and who holds it -- with nothing traced (tier A),
the regions that grew when it is not Python's, and the tracer let on for a few settled turns under a
breaker (tier B)."""
from __future__ import annotations

import gc
import json
import sys
import threading
import time
import tracemalloc

import numpy as np
import pytest

from backend.core import measured_run, memory_attribution as ma, memory_tier_b, turn_trace

MB = 1024 * 1024
ME = __name__
RAW = {"enabled": False, "profiles": ["attribution"], "top_stacks": 5, "top_types": 8, "deep_every_turns": 100,
       "phase_poll_s": 0.02, "big_bytes_kb": 64, "max_regions": 1000, "census_chunk": 500,
       "native_trigger_mb_per_turn": 1.0,
       "tier_a": {"min_container_len_growth": 1, "min_growth_looks": 2, "sample_entries": 8},
       "retainers": {"target_types": 3, "samples_per_type": 2, "skip_types": [], "max_depth": 8, "width": 32,
                     "budget_s": 30, "scan_items": 5000, "label_chars": 60},
       "tier_b": {"min_settled_turn": 3, "max_turns": 2, "max_windows": 1, "frame_depth": 3, "trigger_mb_per_turn": 2.0,
                  "min_resolved_share": 0.5, "max_stall_ms": 500, "max_overhead_ms": 600000, "poll_ms": 10}}
TURN = {"at": "2026-12-27T22:00:00", "spans": [{"name": "brain.fast"}, {"name": "vision.chat"}, {"name": "brain.fast"}]}


class Blob:
    """What a Python leak is made of."""

    def __init__(self):
        self.payload = bytearray(4096)


_LEAK: list = []
_NAMES: list = []
_FRAMES: dict = {}
_CACHE: dict = {}
KB = 1024


def _leak():
    _LEAK.append(Blob())                                               # one line makes every one of them


@pytest.fixture(autouse=True)
def _clean():
    tracemalloc.stop()
    yield
    ma.reset_for_tests()
    _LEAK.clear(), _NAMES.clear(), _FRAMES.clear(), _CACHE.clear()
    gc.enable()


class Host:
    """A recorder over a footprint the test sets. Its rows are kept as text in one buffer: a row kept
    as a dict in a list would itself be what the next look finds new."""

    def __init__(self, clock=time.monotonic, **changed):
        self.sink, self.footprint, self.marked, self.stall_ms, self.settled = bytearray(), 500.0, [], 0.0, 0
        self.regions = {"malloc_large": {"mb": 4.0, "count": 2}}
        self.recorder = ma.Recorder(ma.parse({**RAW, **changed}), self.put, truth=self.truth, regions=lambda: dict(self.regions),
                                    phases=lambda: list(self.marked), stalled=lambda began: self.stall_ms,
                                    settle=self.settle, clock=clock)

    def put(self, row):
        self.sink += json.dumps(row).encode() + b"\n"

    def settle(self):
        self.settled += 1

    def truth(self):
        return {"footprint_mb": self.footprint, "compressed_mb": 40.0}

    @property
    def rows(self):
        return [json.loads(line) for line in self.sink.decode().splitlines()]

    def of(self, kind):
        return [row for row in self.rows if row["kind"] == kind]

    def turn(self, record=TURN):
        self.recorder.turn(record)
        self.recorder.drain()
        return self.of(ma.TURN)[-1]

    def mark(self, phase):
        """A new phase: its look (the last one written)."""
        self.marked.append(phase)
        self.recorder.drain()
        return self.of(ma.DEEP)[-1]

    def begun(self, *phases):
        """Past the boot, into a phase, with its first look taken."""
        self.marked.append("boot")
        self.recorder.drain()
        for phase in phases or ("voice",):
            self.mark(phase)
        return self


def _tier_b(**changed):
    return {"tier_b": {**RAW["tier_b"], **changed}}


def _tier_a(**changed):
    return {"tier_a": {**RAW["tier_a"], **changed}}


# ---------------------------------------------------------------- a turn, and when a look is taken
def test_a_turn_is_one_row_with_the_os_figure_and_what_the_turn_ran_and_nothing_is_traced():
    host = Host().begun()
    row = host.turn()
    assert row == {"kind": "turn", "t": row["t"], "n": 1, "phase": "voice", "stages": ["brain.fast", "vision.chat"],
                   "footprint_mb": 500.0, "compressed_mb": 40.0, "traced": False}
    assert abs(row["t"] - time.time()) < 60 and host.turn()["n"] == 2
    assert not tracemalloc.is_tracing()


def test_the_boot_is_not_looked_into_and_every_later_phase_begins_with_a_look():
    host = Host()
    host.marked.append("boot")
    host.recorder.drain()
    assert host.rows == []
    first = host.mark("voice")
    assert (first["why"], first["phase"], first["n"], first["turns"]) == ("phase voice", "voice", 0, 0)
    assert first["held_mb"] is None and first["python_mb"] is None and first["native_mb"] is None
    assert "tier_b" not in first and first["escalated"] is False     # a phase's first look never opens a window
    host.recorder.drain()
    assert len(host.of(ma.DEEP)) == 1                                  # the same phase again is no new look
    host.turn()
    assert (host.mark("sight")["why"], host.turn()["phase"]) == ("phase sight", "sight")


def test_a_look_is_due_every_so_many_turns_of_the_phase_not_of_the_run():
    host = Host(deep_every_turns=2).begun()
    for _ in range(3):
        host.turn()
    assert [look["why"] for look in host.of(ma.DEEP)] == ["phase voice", "turn 2 of the phase"]
    host.mark("sight")                                                 # the count begins again
    host.turn()
    assert len(host.of(ma.DEEP)) == 3
    host.turn()
    last = host.of(ma.DEEP)[-1]
    assert (last["why"], last["n"], last["turns"], last["phase"]) == ("turn 2 of the phase", 5, 2, "sight")


def test_a_run_no_guide_marks_is_one_phase_and_still_looked_into():
    host = Host(deep_every_turns=2)
    for _ in range(4):
        host.turn()
    looks = host.of(ma.DEEP)
    assert [(look["phase"], look["n"]) for look in looks] == [("", 2), ("", 4)]
    assert looks[0]["held_mb"] is None and looks[1]["held_mb"] == 0.0


def test_a_look_collects_first_and_says_what_the_block_kept():
    host = Host().begun()
    host.turn(), host.turn()
    host.footprint = 512.5
    class Ring:
        pass
    a, b = Ring(), Ring()
    a.other, b.other = b, a
    del a, b                                                           # garbage: only a collection frees it
    gc.disable()
    look = host.mark("idle")
    assert look["collected"] >= 2 and look["types"].get(f"{ME}.Ring") is None
    assert (look["turns"], look["held_mb"], look["before"], look["after"]) == (
        2, 12.5, {"footprint_mb": 512.5, "compressed_mb": 40.0}, {"footprint_mb": 512.5, "compressed_mb": 40.0})
    assert look["traced"] is False and look["cost_ms"] >= 0 and abs(look["t"] - time.time()) < 60
    assert host.settled == 2                                           # the row queue is written out before each look


def test_the_footprint_a_look_keeps_is_read_after_the_garbage_is_gone():
    host = Host().begun()

    class Cycle:
        def __init__(self):
            self.me = self

        def __del__(self):
            host.footprint -= 30.0                                     # what its memory was, given back

    gc.disable()                                                       # nothing collects it before the look does
    host.footprint += 30.0
    Cycle()
    look = host.mark("idle")
    assert (look["before"]["footprint_mb"], look["after"]["footprint_mb"]) == (530.0, 500.0)
    assert look["held_mb"] == 0.0 and look["collected"] >= 1           # garbage is not what the block kept


def test_a_look_after_one_that_failed_says_what_was_kept_and_nothing_of_the_split(monkeypatch):
    host = Host()
    host.marked.append("boot")
    host.recorder.drain()
    real = ma.memory_census.buffers
    monkeypatch.setattr(ma.memory_census, "buffers", lambda *a, **k: 1 / 0)
    host.marked.append("voice")
    host.recorder.drain()                                              # the first look fails after the footprint was read
    assert [row["why"] for row in host.of(ma.ERROR)] == ["ZeroDivisionError: division by zero"] and host.of(ma.DEEP) == []
    monkeypatch.setattr(ma.memory_census, "buffers", real)
    host.footprint += 5.0
    look = host.mark("idle")                                           # nothing to compare Python's part with yet
    assert (look["held_mb"], look["python_mb"], look["native_mb"], look["escalated"]) == (5.0, None, None, False)
    assert len(host.of(ma.ERROR)) == 1


def test_what_a_block_kept_is_measured_from_the_look_before_it():
    host = Host().begun()
    host.footprint = 510.0
    assert host.mark("a")["held_mb"] == 10.0
    host.footprint = 507.0
    assert host.mark("b")["held_mb"] == -3.0
    host.footprint = None
    assert host.mark("c")["held_mb"] is None
    host.footprint = 600.0
    assert host.mark("d")["held_mb"] is None                           # nothing to measure from


# ---------------------------------------------------------------- tier A: what survived, with nothing traced
def test_a_python_leak_is_named_by_type_and_by_who_holds_it_with_nothing_traced():
    host = Host().begun()
    for _ in range(3):
        _LEAK.append(Blob())
        host.turn()
    look = host.mark("idle")
    assert not tracemalloc.is_tracing() and look["traced"] is False and "made" not in look and "stacks" not in look
    assert look["types"][f"{ME}.Blob"] == 3 and look["survivors"] >= 3
    assert look["grown"]["types"][f"{ME}.Blob"] == 3
    assert look["retainers"][f"module {ME}._LEAK -> list[3] -> {ME}.Blob"] == 2      # samples_per_type of them
    assert look["retainers"][f"module {ME}._LEAK -> list (+3)"] == 1                 # and the container that grew
    assert look["containers"] >= 1


def test_arrays_put_in_a_dict_that_was_already_there_are_found_weighed_and_their_holder_named():
    host = Host().begun()
    for n in range(3):
        _FRAMES[f"frame{n}"] = np.ones(2 * MB, dtype=np.uint8)
        host.turn()
    host.footprint += 6.0
    look = host.mark("idle")
    assert not gc.is_tracked(_FRAMES) and not tracemalloc.is_tracing()  # a dict the collector does not list
    assert look["buffers"] == 3 and look["grown"]["native"]["ndarray"] == {"count": 3, "mb": 6.0}
    assert look["python_mb"] == pytest.approx(6.0, abs=0.05) and look["native_mb"] == pytest.approx(0.0, abs=0.05)
    paths = {path: seen for path, seen in look["retainers"].items() if "ndarray" in path}
    assert len(paths) == 2 and all(seen == 1 for seen in paths.values())
    assert all(path.startswith(f"module {ME}._FRAMES -> dict[3].frame") and path.endswith("numpy.ndarray (2.0 MB)") for path in paths)
    assert look["asked_mb"] == pytest.approx(6.0, abs=0.05) and look["named_mb"] == pytest.approx(6.0, abs=0.05)
    assert look["escalated"] is False and "regions" not in look


def test_a_container_that_grew_with_things_the_collector_does_not_list_is_still_named():
    host = Host().begun()
    _NAMES.extend(f"name {n}" for n in range(5))                       # strings: no object survives to be counted
    look = host.mark("idle")
    assert look["retainers"][f"module {ME}._NAMES -> list (+5)"] == 1 and look["containers"] >= 1
    assert f"{ME}.Blob" not in look["types"]


def test_what_was_there_at_the_look_before_is_never_what_survived():
    _LEAK.extend(Blob() for _ in range(4))
    _FRAMES["old"] = np.ones(MB, dtype=np.uint8)
    host = Host().begun()
    look = host.mark("idle")
    assert f"{ME}.Blob" not in look["types"] and look["buffers"] == 0
    assert not any("_LEAK" in path or "_FRAMES" in path for path in look["retainers"])


def test_only_the_heaviest_new_types_are_asked_about_and_never_one_the_policy_skips():
    class Light:
        pass

    class Lighter:
        pass
    host = Host(retainers={**RAW["retainers"], "target_types": 1, "skip_types": [f"{ME}.Blob"]}).begun()
    # By weight: Blob, Light, Lighter. Blob is skipped, so the one type asked about is Light -- not Blob
    # (the heaviest), and not Lighter as well (one type was asked for).
    _LEAK.extend([Blob() for _ in range(60)] + [Light() for _ in range(40)] + [Lighter() for _ in range(20)])
    look = host.mark("idle")
    asked = [path for path in look["retainers"] if path.endswith((".Blob", "Light", "Lighter"))]
    assert asked and all(path.endswith("Light") for path in asked)
    assert look["asked_mb"] < 0.1                                      # forty small objects and a list: kilobytes
    assert look["types"][f"{ME}.Blob"] == 60                           # counted all the same


def test_each_instance_asked_about_stands_for_an_equal_share_of_its_types_weight():
    host = Host(retainers={**RAW["retainers"], "samples_per_type": 3})
    things = [Blob() for _ in range(5)]
    asked = host.recorder._heaviest(things, {f"{ME}.Blob": [5, 6 * MB]})
    assert [one[0] for one in asked] == things[:3]                     # three asked about, of five
    assert [one[2] for one in asked] == [2.0, 2.0, 2.0]                # 6 MB between them: 2 MB each


def test_no_more_types_are_reported_than_asked_and_no_more_containers_asked_about():
    class Second:
        pass

    class Third:
        pass
    host = Host(top_types=2, retainers={**RAW["retainers"], "target_types": 1}).begun()
    _LEAK.extend([Blob() for _ in range(5)] + [Second() for _ in range(3)] + [Third()])
    _NAMES.extend(letter * 2000 for letter in "abc")
    look = host.mark("idle")
    assert list(look["types"]) == [f"{ME}.Blob", f"{__name__}.{Second.__qualname__}"]   # three new types; two told
    assert look["containers"] >= 2                                     # both containers are counted
    # ... and the one asked about is the one whose new entries weigh the most: three strings the collector
    # does not list, against five Blobs that are weighed as survivors.
    assert [path for path in look["retainers"] if "(+" in path] == [f"module {ME}._NAMES -> list (+3)"]


def test_the_largest_new_buffers_of_a_kind_are_the_ones_asked_about_and_stand_for_all_of_it():
    host = Host().begun()
    _FRAMES.update(small=np.ones(MB, dtype=np.uint8), big=np.ones(4 * MB, dtype=np.uint8), mid=np.ones(2 * MB, dtype=np.uint8))
    look = host.mark("idle")
    assert {path.rsplit(" -> ", 1)[1] for path in look["retainers"] if "ndarray" in path} == {
        "numpy.ndarray (4.0 MB)", "numpy.ndarray (2.0 MB)"}
    assert look["asked_mb"] == pytest.approx(7.0, abs=0.05) and look["named_mb"] == pytest.approx(7.0, abs=0.05)


def test_a_holder_that_cannot_be_named_is_not_counted_as_named():
    host = Host(retainers={**RAW["retainers"], "max_depth": 1}).begun()
    _FRAMES["deep"] = {"inner": {"frame": np.ones(3 * MB, dtype=np.uint8)}}
    look = host.mark("idle")
    assert any(path.startswith("(deeper than 1)") and "ndarray" in path for path in look["retainers"])
    assert look["asked_mb"] >= 3.0 and look["named_mb"] < 0.1


def test_what_the_instrument_itself_holds_a_thing_by_is_never_its_holder():
    # A look holds what it found: the list of everything, the buffers it weighed, what it is about to ask
    # of. One step up from a thing (max_depth 1) the first holder is told -- and it is never one of those.
    host = Host(retainers={**RAW["retainers"], "max_depth": 1}).begun()
    _FRAMES["deep"] = {"inner": {"frame": np.ones(3 * MB, dtype=np.uint8)}}
    _LEAK.extend(Blob() for _ in range(3))
    look = host.mark("idle")
    assert look["retainers"]["(deeper than 1) dict[1].frame -> numpy.ndarray (3.0 MB)"] == 1
    assert look["retainers"][f"(deeper than 1) list[3] -> {ME}.Blob"] == 2
    assert not any("tuple[" in path or "Look[" in path for path in look["retainers"])


def test_no_look_ever_reports_the_recorders_own_state_or_the_way_it_was_asked():
    host = Host(deep_every_turns=1).begun()
    host.turn(), host.turn()                                           # looks a turn asked for,
    for phase in ("sight", "idle", "wrap_up"):                         # and looks nobody spoke before
        host.mark(phase)
    looks = host.of(ma.DEEP)
    said = [path for look in looks[1:] for path in look["retainers"]]   # the first only remembers
    assert len(looks) == 6 and "retainers" not in looks[0]
    # (The host's own things are held THROUGH the recorder -- "Recorder._put -> method -> Host ..." -- and are told.)
    assert not any("memory_attribution.Recorder -> dict" in path or "_queue" in path for path in said), said


def test_the_heap_as_it_is_now_is_told_beside_what_changed():
    _FRAMES["old"] = np.ones(MB, dtype=np.uint8)
    host = Host().begun()
    _FRAMES["new"] = np.ones(MB, dtype=np.uint8)
    look = host.mark("idle")
    assert look["native"]["ndarray"]["count"] >= 2 and look["native"]["ndarray"]["mb"] >= 2.0
    assert max(look["holders"].values()) >= 2 * MB


# ---------------------------------------------------------------- tier A: a container that keeps growing
def _fill(host, entries, each_kb, turns=3):
    """One more block of the phase: *turns* turns that put *entries* strings of *each_kb* into _CACHE; its look."""
    for n in range(turns):
        for _ in range(entries // turns):
            _CACHE[f"key {len(_CACHE):06d}"] = f"{len(_CACHE):08d}" * (each_kb * KB // 8)
        if n == turns - 1:
            host.footprint += entries * each_kb / KB
        host.turn()
    return host.of(ma.DEEP)[-1]


def test_a_dict_of_strings_that_keeps_growing_is_named_with_nothing_traced():
    # The leak no survivor shows: a dict the collector does not list, filled with strings it does not list either.
    host = Host(deep_every_turns=3, **_tier_a(min_container_len_growth=32, sample_entries=16)).begun()
    warm, first, second = _fill(host, 120, 60), _fill(host, 120, 60), _fill(host, 120, 60)
    assert not gc.is_tracked(_CACHE) and not tracemalloc.is_tracing() and host.of(ma.TRACE) == []
    held = f"module {ME}._CACHE -> dict"
    assert warm["retainers"][f"{held} (+120)"] == 1 and warm["growing"] == []        # a warm-up block is no run
    assert first["retainers"][f"{held} (+120)"] == 1 and first["growing"] == []      # once is a cache that filled
    assert second["retainers"][f"{held} (+120, growing 2 looks in a row)"] == 1
    assert second["growing"] == [{"held by": held, "grew": 120, "looks": 2, "mb": pytest.approx(7.03, abs=0.1)}]
    for look in (warm, first, second):                                 # its bytes are Python's, and have a name
        assert look["python_mb"] == pytest.approx(7.03, abs=0.1) and look["native_mb"] == pytest.approx(0.0, abs=0.1)
        assert look["asked_mb"] == pytest.approx(7.03, abs=0.1) and look["named_mb"] == pytest.approx(7.03, abs=0.1)
        assert look["traced"] is False and "stacks" not in look
    assert "tier_b.min_resolved_share" in first["tier_b"] and "tier_b.min_resolved_share" in second["tier_b"]


def test_a_cache_that_fills_once_is_told_and_never_called_growing():
    host = Host(deep_every_turns=3, **_tier_a(min_container_len_growth=32)).begun()
    _fill(host, 0, 1)
    filled, after, later = _fill(host, 60, 1), _fill(host, 0, 1), _fill(host, 0, 1)
    assert any("_CACHE -> dict (+60)" in path for path in filled["retainers"])
    assert [look["growing"] for look in (filled, after, later)] == [[], [], []]
    assert not any("_CACHE" in path for look in (after, later) for path in look["retainers"])


def test_a_run_of_growth_ends_at_a_look_that_found_none_and_begins_again():
    host = Host(deep_every_turns=3, **_tier_a(min_container_len_growth=32)).begun()
    _fill(host, 0, 1)
    looks = [_fill(host, entries, 1) for entries in (60, 60, 0, 60, 60, 60)]
    assert [[one["looks"] for one in look["growing"]] for look in looks] == [[], [2], [], [], [2], [3]]


def test_a_container_made_since_is_weighed_once_itself_among_the_survivors_and_its_entries_here():
    host = Host().begun()
    names = [f"n{n:07d}" for n in range(100_000)]
    _LEAK.append(names)
    look = host.mark("idle")
    table, entries = sys.getsizeof(names) / MB, 100_000 * sys.getsizeof("n0000000") / MB
    assert table > 0.7 and look["python_mb"] == pytest.approx(table + entries, abs=0.2)   # not the table twice
    assert look["retainers"][f"module {ME}._LEAK -> list[1] -> list (+100000)"] == 1


@pytest.mark.parametrize("sampled, about_mb", [(4, 1.0), (1, 4.0)])
def test_the_newest_entries_a_policy_asks_for_are_the_ones_weighed(sampled, about_mb):
    host = Host(**_tier_a(sample_entries=sampled)).begun()
    _NAMES.extend(["a" * KB, "b" * KB, "c" * KB, "d" * MB])            # four more; the newest is the heavy one
    look = host.mark("idle")
    assert look["python_mb"] == pytest.approx(about_mb, abs=0.1)       # four times the average of those read


@pytest.mark.parametrize("more, told", [(10, False), (11, True), (12, True)])
def test_a_container_is_told_only_when_it_holds_the_policys_least_more(more, told):
    host = Host(**_tier_a(min_container_len_growth=11)).begun()
    _NAMES.extend(f"name {n}" for n in range(more))
    look = host.mark("idle")
    assert any("_NAMES" in path for path in look["retainers"]) is told


def test_the_run_a_container_is_on_needs_the_policys_looks_in_a_row():
    host = Host(deep_every_turns=3, **_tier_a(min_container_len_growth=32, min_growth_looks=3)).begun()
    _fill(host, 0, 1)
    looks = [_fill(host, 60, 1) for _ in range(4)]
    assert [[one["looks"] for one in look["growing"]] for look in looks] == [[], [], [3], [4]]
    assert [path for path in looks[1]["retainers"] if "_CACHE" in path] == [f"module {ME}._CACHE -> dict (+60)"]


def test_the_growing_come_first_of_those_asked_about_then_the_heaviest():
    host = Host(deep_every_turns=3, retainers={**RAW["retainers"], "target_types": 1},
                **_tier_a(min_container_len_growth=32)).begun()
    _fill(host, 0, 1), _fill(host, 60, 1)
    _NAMES.extend("n" * (40 * KB) + str(n) for n in range(40))         # heavier, and grew at this look only
    look = _fill(host, 60, 1)
    assert [path for path in look["retainers"] if "(+" in path] == [f"module {ME}._CACHE -> dict (+60, growing 2 looks in a row)"]
    assert look["containers"] >= 2 and look["python_mb"] == pytest.approx(1.56 + 0.06, abs=0.1)  # both are weighed


# ---------------------------------------------------------------- tier A hooks nothing, and sees none of itself
def test_tier_a_installs_no_hook_and_a_first_selector_compiles_within_the_breakers_bound():
    soupsieve = pytest.importorskip("soupsieve")
    before = (sys.gettrace(), sys.getprofile(), list(gc.callbacks), len(sys._current_frames()))
    host = Host(deep_every_turns=1).begun()
    host.turn(), host.turn()                                           # two looks: a block is open between them
    assert (sys.gettrace(), sys.getprofile(), list(gc.callbacks), len(sys._current_frames())) == before
    assert not tracemalloc.is_tracing() and gc.isenabled()
    soupsieve.purge()
    began = time.perf_counter()
    soupsieve.compile("div.tier-a > p:nth-child(2n+1):not(.hidden)")
    took_ms = (time.perf_counter() - began) * 1000.0
    bar = ma.parse(measured_run.section(ma.SECTION)).tier_b.max_stall_ms
    assert took_ms < bar, f"a first selector took {took_ms:.0f} ms under tier A (the breaker's bound is {bar:.0f})"


def test_repeated_looks_on_a_quiet_heap_find_nothing_of_the_instruments_own():
    host = Host(deep_every_turns=1).begun()
    for _ in range(3):
        host.turn()                                                    # past the first looks: what a look itself warms up
    quiet = len(host.of(ma.DEEP))
    for _ in range(4):
        host.turn()
    looks = host.of(ma.DEEP)[quiet:]
    assert len(looks) == 4
    for look in looks:
        assert (look["survivors"], look["buffers"], look["containers"], look["retainers"]) == (0, 0, 0, {}), look
        assert look["growing"] == [] and look["asked_mb"] == 0.0
        assert look["python_mb"] == 0.0 and look["types"] == {} and look["grown"].get("types", {}) == {}


def test_the_instrument_keeps_no_more_after_many_looks_than_after_a_few():
    host = Host(deep_every_turns=1).begun()
    for _ in range(4):
        host.turn()
    gc.collect()
    settled, ids = len(gc.get_objects()), len(host.recorder._seen.ids)
    for _ in range(6):
        host.turn()
    gc.collect()
    assert len(gc.get_objects()) - settled <= 5 and abs(len(host.recorder._seen.ids) - ids) <= 5


def test_a_snapshot_is_numbers_and_holds_no_object_alive():
    host = Host().begun()
    blob = Blob()
    host.mark("idle")
    assert sys.getrefcount(blob) == 2                                   # this name, and the call's own argument
    assert id(blob) in set(host.recorder._seen.ids)


def test_a_turn_waits_for_the_worker_as_text_not_as_an_object_a_look_could_find():
    host = Host()
    host.recorder.turn(TURN)
    waiting = host.recorder._asked.get_nowait()
    assert type(waiting) is str and json.loads(waiting)["stages"] == ["brain.fast", "vision.chat"]


# ---------------------------------------------------------------- native escalation
def _native(host, grew_mb, turns, phase="next", regions=None):
    for _ in range(turns):
        host.turn()
    host.footprint += grew_mb
    host.regions = regions or {"malloc_large": {"mb": 4.0 + grew_mb * 0.75, "count": 5},
                               "iosurface": {"mb": grew_mb * 0.25, "count": 1}, "sqlite": {"mb": 0.0, "count": 1}}
    return host.mark(phase)


@pytest.mark.parametrize("held, escalated", [(8.0, False), (8.02, True)])
def test_exactly_half_not_pythons_is_not_the_larger_part(held, escalated):
    row = {"held_mb": held, "python_mb": 4.0, "turns": 1}
    Host().recorder._split(row)
    assert (row["native_mb"], row["escalated"]) == (round(held - 4.0, 2), escalated)


def test_a_block_that_kept_mostly_what_is_not_pythons_says_which_regions_grew():
    host = Host().begun()
    look = _native(host, 40.0, turns=4)
    assert (look["held_mb"], look["python_mb"], look["native_mb"], look["escalated"]) == (40.0, 0.0, 40.0, True)
    assert look["regions"] == {"malloc_large": {"mb": 30.0, "count": 3}, "iosurface": {"mb": 10.0, "count": 1}}
    assert list(look["regions"]) == ["malloc_large", "iosurface"]      # the most first; one that did not grow is left out
    assert not tracemalloc.is_tracing()                                # said without the tracer


def test_regions_are_measured_from_the_look_before_not_from_the_start():
    host = Host().begun()
    _native(host, 40.0, turns=4)
    look = _native(host, 8.0, turns=2, phase="after", regions={"malloc_large": {"mb": 30.0, "count": 5},
                                                                 "iosurface": {"mb": 12.0, "count": 1}})
    assert look["escalated"] and look["regions"] == {"iosurface": {"mb": 2.0, "count": 0}}   # malloc_large shrank


@pytest.mark.parametrize("grew, turns, escalated", [(4.0, 4, False), (4.04, 4, True), (1.0, 0, False), (1.5, 0, True),
                                                     (-20.0, 2, False)])
def test_it_escalates_only_over_the_policys_bound_a_turn_and_an_idle_block_counts_as_one(grew, turns, escalated):
    host = Host().begun()
    look = _native(host, grew, turns)
    assert look["escalated"] is escalated and ("regions" in look) is escalated


def test_a_block_that_kept_mostly_pythons_does_not_escalate():
    host = Host().begun()
    _FRAMES["frame"] = np.ones(8 * MB, dtype=np.uint8)
    look = _native(host, 12.0, turns=1)                                # 8 of the 12 are an array's
    assert look["native_mb"] == pytest.approx(4.0, abs=0.05) and look["escalated"] is False


def test_no_more_regions_are_told_than_asked():
    host = Host(top_types=1).begun()
    assert list(_native(host, 40.0, turns=4)["regions"]) == ["malloc_large"]


def test_region_growth_is_the_difference_by_kind():
    before = {"a": {"mb": 10.0, "count": 4}, "b": {"mb": 5.0, "count": 1}, "gone": {"mb": 9.0, "count": 2}}
    after = {"a": {"mb": 12.26, "count": 3}, "b": {"mb": 5.0, "count": 9}, "new": {"mb": 7.0, "count": 2}}
    assert ma.region_growth(before, after, 5) == {"new": {"mb": 7.0, "count": 2}, "a": {"mb": 2.3, "count": -1}}
    assert ma.region_growth({}, {}, 5) == {} and list(ma.region_growth(before, after, 1)) == ["new"]


def test_the_readers_ask_the_observers_backend_for_this_os(monkeypatch):
    from backend.core.sovereign_observer import platform_backend

    class Backend:
        @staticmethod
        def own_memory():
            return {"footprint": 300 * MB, "compressed": 20 * MB, "internal": 1}

        @staticmethod
        def regions(most):
            assert most == RAW["max_regions"]
            return {"malloc_large": {"dirty": 3 * MB, "swapped": 17 * MB, "virtual": 99 * MB, "count": 3}}
    monkeypatch.setattr(platform_backend, "load", lambda: (Backend, ""))
    assert ma.os_truth()() == {"footprint_mb": 300.0, "compressed_mb": 20.0}
    assert ma.region_reader(ma.parse(RAW))() == {"malloc_large": {"mb": 20.0, "count": 3}}
    monkeypatch.setattr(platform_backend, "load", lambda: (object(), ""))
    assert ma.os_truth()() == {"footprint_mb": None, "compressed_mb": None} and ma.region_reader(ma.parse(RAW))() == {}


def test_the_macs_own_readings_are_whole():
    truth, regions = ma.os_truth()(), ma.region_reader(ma.parse(RAW))()
    if truth["footprint_mb"] is None:
        pytest.skip("this OS has no observer backend yet")
    assert truth["footprint_mb"] > 10 and truth["compressed_mb"] >= 0
    assert regions and all(set(one) == {"mb", "count"} for one in regions.values())


# ---------------------------------------------------------------- tier B: the tracer's window
def _settled_block(host, grew_mb=10.0, turns=3):
    """One more block of the phase: *turns* turns that keep *grew_mb* nobody is named for; its look."""
    for n in range(turns):
        if n == turns - 1:
            host.footprint += grew_mb
        host.turn()
    return host.of(ma.DEEP)[-1]


def _open(**changed):
    """A host whose second block of the phase opened a window."""
    host = Host(deep_every_turns=3, **changed).begun()
    _settled_block(host)                                               # turns 1-3: the warm-up
    look = _settled_block(host)                                        # turns 4-6: settled, and it kept 10 MB
    assert look["tier_b"] == "" and tracemalloc.is_tracing()
    return host


def test_the_tracer_is_off_until_a_settled_block_keeps_memory_nobody_is_named_for():
    host = Host(deep_every_turns=3).begun()
    warm = _settled_block(host, grew_mb=300.0)                         # a first-use load: kept, and never traced
    assert warm["settled"] is False and "tier_b.min_settled_turn" in warm["tier_b"]
    assert not tracemalloc.is_tracing() and host.of(ma.TRACE) == []
    look = _settled_block(host)
    assert look["settled"] is True and look["tier_b"] == "" and tracemalloc.is_tracing()
    assert tracemalloc.get_traceback_limit() == RAW["tier_b"]["frame_depth"]
    opened = host.of(ma.TRACE)
    assert [(row["state"], row["turns"], row["tier_b_tripped"], row["why"], row["frame_depth"]) for row in opened] == [
        ("opened", 0, False, "", 3)]
    assert host.rows.index(opened[0]) == host.rows.index(look) + 1     # said right after the look that asked for it


@pytest.mark.parametrize("settled_from, first_settled_block", [(1, 1), (4, 2), (5, 3), (7, 3)])
def test_a_block_is_settled_when_it_began_at_or_after_the_policys_turn_of_its_phase(settled_from, first_settled_block):
    host = Host(deep_every_turns=3, **_tier_b(min_settled_turn=settled_from, trigger_mb_per_turn=1e9)).begun()
    looks = [_settled_block(host) for _ in range(3)]                   # they begin at turns 1, 4 and 7
    assert [look["settled"] for look in looks] == [n >= first_settled_block for n in (1, 2, 3)]


def test_a_new_phase_begins_unsettled_again():
    host = Host(deep_every_turns=3, **_tier_b(trigger_mb_per_turn=1e9)).begun()
    _settled_block(host), _settled_block(host)
    assert host.mark("sight")["settled"] is True                       # the look that closes voice's third block
    assert [_settled_block(host)["settled"], _settled_block(host)["settled"]] == [False, True]


def test_a_block_whose_holder_tier_a_named_never_opens_a_window():
    host = Host(deep_every_turns=3).begun()
    _settled_block(host)
    for n in range(3):
        _FRAMES[f"frame{n}"] = np.ones(4 * MB, dtype=np.uint8)
    look = _settled_block(host, grew_mb=12.0)
    assert "tier_b.min_resolved_share" in look["tier_b"] and not tracemalloc.is_tracing() and host.of(ma.TRACE) == []


def test_a_block_under_the_bound_never_opens_a_window():
    host = Host(deep_every_turns=3).begun()
    _settled_block(host)
    assert "tier_b.trigger_mb_per_turn" in _settled_block(host, grew_mb=6.0)["tier_b"] and not tracemalloc.is_tracing()


def test_a_window_lasts_its_turns_then_says_which_stacks_still_hold_memory_and_the_tracer_is_off_again():
    host = _open()
    _leak()
    first = host.turn()
    assert first["traced"] is True and tracemalloc.is_tracing() and len(host.of(ma.DEEP)) == 3
    _leak()
    _NAMES.append(bytearray(3 * MB))                                   # large enough to be the top stacks,
    _NAMES.append(bytearray(2 * MB))                                   # each from its own line
    assert host.turn()["traced"] is True and not tracemalloc.is_tracing()
    look, closed = host.of(ma.DEEP)[-1], host.of(ma.TRACE)[-1]
    assert (look["why"], look["traced"], look["turns"]) == ("turn 8 of the phase", True, 2)
    assert [one["mb"] for one in look["stacks"][:2]] == [3.0, 2.0]
    assert all("test_memory_attribution.py" in one["stack"] for one in look["stacks"][:2])
    assert 2 <= len(look["stacks"]) <= 5 and "made" not in look
    assert look["types"][f"{ME}.Blob"] == 2                            # tier A's own findings, as at any look
    assert (closed["state"], closed["turns"], closed["tier_b_tripped"], closed["why"], closed["phase"]) == (
        "closed", 2, False, "", "voice")
    assert "tier_b" not in look
    assert host.turn()["traced"] is False
    after = host.of(ma.DEEP)[-1]
    assert (after["why"], after["traced"]) == ("turn 9 of the phase", False) and "stacks" not in after


def test_no_more_stacks_are_told_than_the_policy_asks():
    host = _open(top_stacks=1)
    _NAMES.extend([bytearray(3 * MB), bytearray(2 * MB)])
    _NAMES.append(bytearray(4 * MB))
    host.turn(), host.turn()
    assert [one["mb"] for one in host.of(ma.DEEP)[-1]["stacks"]] == [5.0]   # one line made two of them


def test_the_closing_look_reads_the_tracer_once_and_stops_it_before_anything_else_is_made(monkeypatch):
    host, order = _open(), []
    for owner, name in ((memory_tier_b, "alive"), (ma.memory_census, "buffers"), (ma.memory_snapshot, "look"),
                        (ma.memory_retainers, "paths"), (memory_tier_b, "stacks")):
        def spy(*args, _real=getattr(owner, name), _name=name, **more):
            order.append((_name, tracemalloc.is_tracing()))
            return _real(*args, **more)
        monkeypatch.setattr(owner, name, spy)
    host.turn(), host.turn()
    assert order == [("alive", True), ("stacks", False), ("buffers", False), ("look", False), ("paths", False)]
    assert host.of(ma.TRACE)[-1]["state"] == "closed"


def test_the_work_done_with_the_tracer_on_and_the_work_after_it_are_said_apart():
    now = {"t": 9000.0}                                                # a clock that did not begin at nothing

    def clock():
        now["t"] += 0.4                                                # every reading of the clock is 400 ms on
        return now["t"]
    host = _open(clock=clock, **_tier_b(max_overhead_ms=500))
    host.turn(), host.turn()
    look, closed = host.of(ma.DEEP)[-1], host.of(ma.TRACE)[-1]
    assert 400 < look["cost_ms"] < 60_000                              # what the look took, not when it was taken
    # Traced: from the look's first reading of the clock to the one after the tracer stopped. The rest of the
    # look -- several more readings -- is over the bound by itself, off the loop and untraced: it trips nothing.
    assert (closed["state"], closed["tier_b_tripped"], closed["overhead_ms"]) == ("closed", False, 400)
    assert closed["post_ms"] == look["cost_ms"] - 400 and closed["post_ms"] > 500
    opened = host.of(ma.TRACE)[0]
    assert (opened["state"], opened["overhead_ms"], opened["post_ms"]) == ("opened", 0, 0)


def test_a_window_begins_with_an_empty_table_so_what_it_names_was_allocated_inside_it():
    tracemalloc.start(1)
    before = bytearray(5 * MB)                                         # someone else's tracing saw this one
    host = _open()
    _NAMES.append(bytearray(3 * MB))
    host.turn(), host.turn()
    assert [one["mb"] for one in host.of(ma.DEEP)[-1]["stacks"]][:1] == [3.0] and before
    assert 5.0 not in [one["mb"] for one in host.of(ma.DEEP)[-1]["stacks"]]


@pytest.mark.parametrize("settled, every, turns", [(3, 3, 2), (1, 2, 1), (4, 2, 3), (5, 3, 2)])
def test_a_window_opens_and_closes_within_the_turns_the_tracer_says_a_phase_needs(settled, every, turns):
    changed = _tier_b(min_settled_turn=settled, max_turns=turns)
    host = Host(deep_every_turns=every, **changed).begun()
    needed = memory_tier_b.turns_needed(ma.parse({**RAW, **changed}).tier_b, every)
    for turn in range(1, needed + 1):
        host.footprint += 10.0
        host.turn()
        assert [row["state"] for row in host.of(ma.TRACE)] == (
            [] if turn < needed - turns else ["opened"] if turn < needed else ["opened", "closed"]), turn
    assert host.of(ma.TRACE)[-1]["turns"] == turns


def test_looks_go_on_every_so_many_turns_once_the_window_is_over():
    host = _open()
    host.turn(), host.turn()                                           # turns 7 and 8: the window
    host.turn()                                                        # turn 9: a look is due again
    last = host.of(ma.DEEP)[-1]
    assert (last["why"], last["traced"]) == ("turn 9 of the phase", False)
    assert "1 window(s)" in last["tier_b"]                             # max_windows: no second one


def test_a_new_phase_ends_the_window_so_a_first_turn_is_never_traced():
    host = _open()
    host.turn()
    look = host.mark("sight")
    closed = host.of(ma.TRACE)[-1]
    assert not tracemalloc.is_tracing() and (closed["state"], closed["turns"]) == ("closed", 1)
    assert (look["why"], look["traced"]) == ("phase sight", True) and host.turn()["traced"] is False


def test_a_stall_trips_the_breaker_and_tracing_stops_at_once_and_tier_a_goes_on(caplog):
    host = _open()
    host.stall_ms = 500.0
    host.recorder.drain()
    assert tracemalloc.is_tracing()                                    # exactly the bound: not over it
    host.stall_ms = 501.0
    with caplog.at_level("WARNING"):
        host.recorder.drain()                                          # no turn: the worker's own check
    assert not tracemalloc.is_tracing()
    tripped = host.of(ma.TRACE)[-1]
    assert (tripped["state"], tripped["tier_b_tripped"], tripped["stall_ms"], tripped["turns"]) == ("tripped", True, 501, 0)
    assert "tier_b.max_stall_ms" in tripped["why"] and "tier_b_tripped=true" in caplog.text
    assert len(host.of(ma.DEEP)) == 3                                  # stopped at once: no look taken first
    _LEAK.extend(Blob() for _ in range(3))
    host.turn(), host.turn()
    look = _settled_block(host, turns=1)                               # turn 9: tier A, as before
    assert look["traced"] is False and look["types"][f"{ME}.Blob"] == 3 and "breaker" in look["tier_b"]
    assert not tracemalloc.is_tracing() and len(host.of(ma.TRACE)) == 2


def test_the_breaker_is_asked_before_a_turn_is_counted():
    host = _open()
    host.stall_ms = 9000.0
    row = host.turn()
    assert row["traced"] is False and host.of(ma.TRACE)[-1]["turns"] == 0 and not tracemalloc.is_tracing()


def test_the_worker_trips_the_breaker_by_itself_while_nobody_speaks():
    host = _open(phase_poll_s=30.0)                                    # only the breaker's own period can be this quick
    assert host.recorder._wait_s() == 0.01
    host.recorder.start()
    host.stall_ms = 2000.0
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and len(host.of(ma.TRACE)) < 2:
        time.sleep(0.005)
    host.recorder.close()
    assert not tracemalloc.is_tracing() and host.of(ma.TRACE)[-1]["tier_b_tripped"] is True


def test_closing_wakes_the_worker_instead_of_waiting_out_its_poll():
    host = Host(phase_poll_s=30.0)
    host.recorder.start()
    worker = next(thread for thread in threading.enumerate() if thread.name == ma.NAME)
    assert worker.daemon                                               # a kernel that ends is never kept alive by it
    host.recorder.close()
    worker.join(timeout=10.0)
    assert not worker.is_alive() and host.rows == []                   # and what woke it is not answered as a turn


def test_the_worker_waits_the_phase_poll_while_nothing_is_traced_and_never_longer_than_it():
    host = Host()
    assert host.recorder._wait_s() == 0.02
    slow = _open(**_tier_b(poll_ms=5000))
    assert slow.recorder._wait_s() == 0.02


def test_the_instruments_own_work_over_the_bound_trips_it_as_the_window_ends():
    now = {"t": 0.0}

    def clock():
        now["t"] += 0.4                                                # every reading of the clock is 400 ms on
        return now["t"]
    host = _open(clock=clock, **_tier_b(max_overhead_ms=399))
    host.turn(), host.turn()
    ended = host.of(ma.TRACE)[-1]
    assert (ended["state"], ended["tier_b_tripped"]) == ("tripped", True) and "tier_b.max_overhead_ms" in ended["why"]
    assert ended["overhead_ms"] == 400 and "took 400 ms" in ended["why"] and not tracemalloc.is_tracing()
    host.turn()
    assert "breaker" in host.of(ma.DEEP)[-1]["tier_b"]


def test_the_stall_is_asked_of_the_time_the_window_began():
    asked = []
    host = _open(clock=lambda: 77.0)
    host.recorder._stalled = lambda began: asked.append(began) or 0.0
    host.recorder.drain()
    assert asked == [77.0]


# ---------------------------------------------------------------- failures, the worker, the settings
def test_a_reader_that_fails_is_a_row_saying_so_never_an_exception():
    host = Host().begun()
    host.recorder._truth = lambda: 1 / 0
    host.recorder.turn(TURN)                                           # the event loop's call: never raises
    host.mark("idle")
    assert host.rows[-1]["kind"] == "error" and "ZeroDivisionError" in host.rows[-1]["why"]


def test_the_worker_answers_a_turn_and_a_new_phase_by_itself():
    host = Host()
    host.recorder.start()
    host.recorder.turn(TURN)
    host.marked += ["boot", "voice"]
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and {row["kind"] for row in host.rows} != {ma.TURN, ma.DEEP}:
        time.sleep(0.01)
    host.recorder.close()
    assert {row["kind"] for row in host.rows} == {ma.TURN, ma.DEEP}


def test_the_worker_looks_at_the_phase_when_no_turn_comes():
    host = Host()
    host.recorder.start()
    host.marked += ["boot", "idle"]                                    # nobody speaks
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and not host.rows:
        time.sleep(0.01)
    host.recorder.close()
    assert [(row["kind"], row["why"]) for row in host.rows] == [(ma.DEEP, "phase idle")]


def test_the_settings_are_the_policys_own():
    cfg = ma.parse(RAW)
    assert (cfg.top_stacks, cfg.top_types, cfg.deep_every_turns, cfg.phase_poll_s, cfg.big_bytes, cfg.max_regions) == (
        5, 8, 100, 0.02, 64 * 1024, 1000)
    assert (cfg.census_chunk, cfg.native_trigger_mb_per_turn, cfg.target_types, cfg.samples_per_type) == (500, 1.0, 3, 2)
    assert cfg.limits.max_depth == 8 and cfg.tier_b.max_turns == 2 and cfg.skip_types == frozenset()
    assert (cfg.min_container_len_growth, cfg.min_growth_looks, cfg.sample_entries) == (1, 2, 8)
    assert all(type(value) is int for value in (cfg.min_container_len_growth, cfg.min_growth_looks, cfg.sample_entries))
    assert ma.parse({**RAW, "retainers": {**RAW["retainers"], "skip_types": ["a.B"]}}).skip_types == {"a.B"}
    from backend.core import memory_tier_b
    assert cfg.limits.own_files >= memory_tier_b.OWN_FILES             # the instrument's frames are never a holder


@pytest.mark.parametrize("name", ["enabled", "top_stacks", "top_types", "deep_every_turns", "phase_poll_s", "big_bytes_kb",
                                  "max_regions", "census_chunk", "native_trigger_mb_per_turn", "tier_b", "tier_a"])
def test_a_setting_missing_from_the_policy_is_named(name):
    inner = {"tier_b": "frame_depth|min_settled_turn", "tier_a": "min_container_len_growth"}
    with pytest.raises(ValueError, match=inner.get(name, name)):
        ma.parse({k: v for k, v in RAW.items() if k != name})


@pytest.mark.parametrize("name", ["min_container_len_growth", "min_growth_looks", "sample_entries"])
def test_a_tier_a_setting_missing_from_the_policy_or_not_positive_is_named(name):
    with pytest.raises(ValueError, match=name):
        ma.parse({**RAW, **{"tier_a": {k: v for k, v in RAW["tier_a"].items() if k != name}}})
    with pytest.raises(ValueError, match=name):
        ma.parse({**RAW, **_tier_a(**{name: 0})})


@pytest.mark.parametrize("name", ["target_types", "samples_per_type", "max_depth"])
def test_a_retainer_setting_missing_from_the_policy_is_named(name):
    with pytest.raises(ValueError, match=name):
        ma.parse({**RAW, "retainers": {k: v for k, v in RAW["retainers"].items() if k != name}})


def test_the_shipped_policy_parses_and_keeps_the_tracer_surgical():
    cfg = ma.parse(measured_run.section(ma.SECTION))
    assert cfg.enabled is False and cfg.profiles == {"attribution"}
    assert cfg.tier_b.min_settled_turn >= 2 and cfg.tier_b.max_turns <= 3 and cfg.tier_b.poll_ms <= cfg.tier_b.max_stall_ms
    assert cfg.min_container_len_growth >= 8 and cfg.min_growth_looks >= 2 and cfg.sample_entries >= 8


def test_it_is_armed_by_the_switch_or_by_a_profile_that_asks_for_it():
    off, on = ma.parse(RAW), ma.parse({**RAW, "enabled": True})
    assert not ma.armed_for(off, "soak") and ma.armed_for(off, "attribution") and ma.armed_for(on, "soak")


def _run(tmp_path, monkeypatch, profile):
    (tmp_path / "run.json").write_text(json.dumps({"profile": profile}))
    monkeypatch.setenv(measured_run.ENV, str(tmp_path))
    monkeypatch.setattr(measured_run, "section", lambda name: {
        "memory_attribution": RAW, "queue": {"keep": 64, "flush_every_s": 0.01, "max_bytes": 1 << 20}}[name])


def test_outside_a_measured_run_it_costs_one_lookup(monkeypatch):
    monkeypatch.delenv(measured_run.ENV, raising=False)
    monkeypatch.setattr(measured_run, "section", lambda name: pytest.fail("the policy was read"))
    assert ma.start_if_measured() == "off (not a measured run)"
    assert not tracemalloc.is_tracing() and ma.NAME not in {t.name for t in threading.enumerate()}


def test_a_measured_run_that_does_not_ask_for_it_starts_nothing(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, "soak")
    readers = list(turn_trace._WRITTEN)
    assert ma.start_if_measured().startswith("off (")
    assert not tracemalloc.is_tracing() and ma.NAME not in {t.name for t in threading.enumerate()}
    assert turn_trace._WRITTEN == readers and not (tmp_path / f"{ma.NAME}.jsonl").exists()


def test_the_attribution_profile_arms_it_once_untraced_and_it_hears_every_turn(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, "attribution")
    readers = len(turn_trace._WRITTEN)
    assert ma.start_if_measured().startswith("armed -> ") and ma.start_if_measured() == "already armed"
    assert len(turn_trace._WRITTEN) == readers + 1 and ma.NAME in {t.name for t in threading.enumerate()}
    assert not tracemalloc.is_tracing()                                # armed is not traced
    turn_trace._WRITTEN[-1](TURN)
    kept, deadline = tmp_path / f"{ma.NAME}.jsonl", time.monotonic() + 20.0

    def rows():
        return [json.loads(line) for line in kept.read_text().splitlines()] if kept.exists() else []
    while time.monotonic() < deadline and [row["kind"] for row in rows()] != ["armed", "turn"]:
        time.sleep(0.01)
    assert [row["kind"] for row in rows()] == ["armed", "turn"]
    assert rows()[0]["tier_b"] == {name: float(value) if name.endswith(("_ms", "_share", "_per_turn")) else value
                                   for name, value in RAW["tier_b"].items()}
    assert rows()[0]["deep_every_turns"] == 100 and rows()[0]["profile"] == "attribution"
    assert rows()[0]["tier_b_needs_turns"] == 202                      # looks at 100 and 200, then the window's two


def test_an_armed_run_is_wired_to_the_loop_sentinel_and_writes_its_rows_out_before_a_look(tmp_path, monkeypatch):
    from backend.hud import loop_sentinel

    _run(tmp_path, monkeypatch, "attribution")
    ma.start_if_measured()
    assert ma._armed._stalled is loop_sentinel.worst_stall_ms_since
    assert ma._armed._settle.__func__ is measured_run.RowQueue.flush


def test_a_policy_that_cannot_be_read_is_said_and_the_boot_goes_on(tmp_path, monkeypatch):
    _run(tmp_path, monkeypatch, "attribution")
    monkeypatch.setattr(measured_run, "section", lambda name: {})
    assert ma.start_if_measured().startswith("NOT armed: ValueError")
