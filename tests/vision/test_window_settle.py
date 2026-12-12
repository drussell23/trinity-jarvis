"""A window settling after an action, on the capture stream's own changes (window_settle).

No screen, no stream: the ring is a fake reader holding what each frame said
(``FrameChange``), its commits are told through the real ``ring_commits``,
and the desktop's events and the window's presence are scripted.

The display is 100 x 50 points captured as 200 x 100 pixels (a backing scale
of 2); the target window is (10, 10, 40, 20) points = pixels (20, 20)-(100, 60),
3200 px^2, so with ``flicker_max_window_fraction`` 0.01 a region of at most
32 px^2 is small.
"""
from __future__ import annotations

import asyncio
import json
import types

import pytest

from backend.core.adaptive_poll import LearnedStore
from backend.vision import ring_commits, window_settle
from backend.vision.capture_geometry import CaptureGeometry
from backend.vision.shm_frame_reader import FrameChange, FrameChanges

RING = b"/jarvis_frame_bridge.test_settle"
WINDOW = (10.0, 10.0, 40.0, 20.0)
CARET = (30.0, 30.0, 2.0, 10.0)            # pixels: 20 px^2, inside the window
CLOCK = (180.0, 0.0, 20.0, 6.0)            # pixels: the menu bar, outside the window
BIG = (20.0, 20.0, 60.0, 30.0)             # pixels: most of the window
SETTINGS = {"first_change_initial_s": 0.25, "quiet_initial_s": 0.06, "learned_min_samples": 3,
            "flicker_max_window_fraction": 0.01, "flicker_overlap": 0.5, "flicker_repeats": 2,
            "flicker_max_per_window": 4}


def change(n, dirty=(), *, changed=True, given=True, overflow=False, source=(200, 100), scale=2.0):
    return FrameChange(counter=n, changed=changed, dirty_given=given, dirty_overflow=overflow,
                       dirty=tuple(dirty), size=source, source_size=source, scale_factor=scale)


class Ring:
    """A ring's account of its frames, and its commits told to waiters."""

    def __init__(self) -> None:
        self.frames = []
        self.lapped_after = None
        ring_commits.opened(RING)

    def counter(self) -> int:
        return len(self.frames)

    def changes_since(self, after):
        lapped = self.lapped_after is not None and after < self.lapped_after
        return FrameChanges(len(self.frames), lapped, tuple(self.frames[after:]))

    def commit(self, dirty=(), **kw) -> None:
        self.frames.append(change(len(self.frames) + 1, dirty, **kw))
        ring_commits.woke(RING)


class Desk:
    def __init__(self) -> None:
        self.changed = asyncio.Event()
        self._kinds = []

    def fire(self, kind) -> None:
        self._kinds.append(kind)
        self.changed.set()

    def take(self):
        kinds, self._kinds = self._kinds, []
        self.changed.clear()
        return kinds


@pytest.fixture
def world(tmp_path, monkeypatch):
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()
    monkeypatch.setenv("JARVIS_WINDOW_SETTLE_STATE_DIR", str(tmp_path))
    sizes = []

    def size_points():
        sizes.append(1)
        return w.points
    w = types.SimpleNamespace(points=(100.0, 50.0), sizes=sizes, presence=[], tmp=tmp_path)
    w.timing = LearnedStore(tmp_path / "timing.json")
    w.flicker = window_settle.FlickerBook(tmp_path / "flicker.json")

    async def presence(target):
        w.presence.append(target)
        return w.verdict
    w.verdict = types.SimpleNamespace(state="present", why="", frame=None)
    w.presence_fn = presence

    def make(target=None, **kw):
        ring = Ring()
        desk = Desk()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=size_points,
                                      reader=ring)
        target = target or window_settle.Target(pid=42, window_id=7, frame=WINDOW, bundle="com.test.editor")
        armed = window_settle.arming(source, target, settings=kw.pop("settings", SETTINGS), presence=presence,
                                     desk=desk, timing=w.timing, flicker=w.flicker)
        return ring, desk, armed
    w.make = make
    yield w
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()


def at(delay, fn, *args, **kw):
    asyncio.get_running_loop().call_later(delay, lambda: fn(*args, **kw))


# ------------------------------------------------------------------ what one frame did to the window
def geometry(points=(100.0, 50.0), pixels=(200, 100)):
    return CaptureGeometry(display_id=1, origin=(0.0, 0.0), size=points, pixels=pixels)


def test_a_region_outside_the_window_is_nothing_inside_small_is_noise_and_large_is_a_change():
    g = geometry()
    assert window_settle.in_window(change(1, [CLOCK]), g, WINDOW, 0.01) == (window_settle.NOTHING, [])
    kind, rects = window_settle.in_window(change(1, [CARET]), g, WINDOW, 0.01)
    assert kind == window_settle.NOISE and rects == [(5.0, 5.0, 1.0, 5.0)]   # points from the window's top-left
    assert window_settle.in_window(change(1, [BIG]), g, WINDOW, 0.01)[0] == window_settle.CHANGE
    assert window_settle.in_window(change(1, [CLOCK, BIG]), g, WINDOW, 0.01)[0] == window_settle.CHANGE


def test_a_region_crossing_the_window_edge_counts_only_its_part_inside():
    g = geometry()
    edge = (90.0, 30.0, 40.0, 4.0)                         # 160 px^2, 40 of them inside (x 90..100)
    kind, rects = window_settle.in_window(change(1, [edge]), g, WINDOW, 0.02)
    assert kind == window_settle.NOISE and rects == [(35.0, 5.0, 5.0, 2.0)]
    assert window_settle.in_window(change(1, [edge]), g, WINDOW, 0.01)[0] == window_settle.CHANGE


def test_what_cannot_be_placed_is_a_change_never_still():
    g = geometry()
    assert window_settle.in_window(change(1, [], given=False), g, WINDOW, 0.01)[0] == window_settle.CHANGE
    assert window_settle.in_window(change(1, [CARET], overflow=True), g, WINDOW, 0.01)[0] == window_settle.CHANGE
    assert window_settle.in_window(change(1, [CARET]), None, WINDOW, 0.01)[0] == window_settle.CHANGE
    assert window_settle.in_window(change(1, [CLOCK]), g, None, 0.01)[0] == window_settle.CHANGE   # whole display


def test_a_heartbeat_and_a_window_off_the_picture_are_nothing():
    g = geometry()
    assert window_settle.in_window(change(1, [BIG], changed=False), g, WINDOW, 0.01) == (window_settle.NOTHING, [])
    assert window_settle.in_window(change(1, [BIG]), g, (500.0, 500.0, 10.0, 10.0), 0.01)[0] == window_settle.NOTHING
    assert window_settle.in_window(change(1, []), g, None, 0.01)[0] == window_settle.NOTHING


def test_the_window_is_projected_at_the_frames_own_scale():
    one_x = geometry(pixels=(100, 50))                       # a non-Retina capture of the same display
    kind, rects = window_settle.in_window(change(1, [(15.0, 15.0, 1.0, 3.0)], source=(100, 50)), one_x,
                                          WINDOW, 0.01)
    assert kind == window_settle.NOISE and rects == [(5.0, 5.0, 1.0, 3.0)]
    # The same pixels at 1x are points (30, 30)-(32, 40): below the window's bottom edge (y 10..30).
    assert window_settle.in_window(change(1, [CARET], source=(100, 50)), one_x, WINDOW, 0.01)[0] \
        == window_settle.NOTHING


def test_overlap_is_intersection_over_union():
    assert window_settle.overlap((0, 0, 2, 2), (0, 0, 2, 2)) == 1.0
    assert window_settle.overlap((0, 0, 2, 2), (1, 0, 2, 2)) == pytest.approx(2 / 6)
    assert window_settle.overlap((0, 0, 1, 1), (5, 5, 1, 1)) == 0.0
    assert window_settle.overlap((0, 0, 0, 0), (0, 0, 0, 0)) == 0.0


# ------------------------------------------------------------------ the policy
def test_the_policy_section_is_read_and_a_missing_or_malformed_one_raises(monkeypatch):
    from backend.core import policy_file
    found = window_settle.policy()
    assert set(window_settle._POLICY_KEYS) <= set(found)
    monkeypatch.setattr(policy_file, "section", lambda _name: {"settle": {"quiet_initial_s": 0.3}})
    with pytest.raises(ValueError, match="first_change_initial_s"):
        window_settle.policy()
    bad = dict(SETTINGS, flicker_repeats=1)
    monkeypatch.setattr(policy_file, "section", lambda _name: {"settle": bad})
    with pytest.raises(ValueError, match="malformed"):
        window_settle.policy()
    for key, value in [("flicker_max_window_fraction", 1.0), ("flicker_overlap", 0.0), ("flicker_max_per_window", 0),
                       ("learned_min_samples", 0), ("first_change_initial_s", 0), ("quiet_initial_s", 0)]:
        monkeypatch.setattr(policy_file, "section", lambda _name, k=key, v=value: {"settle": dict(SETTINGS, **{k: v})})
        with pytest.raises(ValueError, match="malformed"):
            window_settle.policy()


# ------------------------------------------------------------------ settles
def test_changed_then_quiet_is_settled_promptly_and_a_commit_made_during_the_action_counts(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            ring.commit([BIG])                               # while the action was being made
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.moved and result.changes == 1
    assert result.waited_s < 0.25                            # quiet 0.06 after the change: never the ceiling


def test_a_blinking_caret_alone_is_learned_as_flicker_and_the_next_settle_ignores_it_from_the_start(world):
    async def blink(times):
        ring, _desk, armed = world.make()
        async with armed as settler:
            for i in range(times):
                at(0.02 + 0.03 * i, ring.commit, [CARET])
            return await settler.settled(3.0)
    first = asyncio.run(blink(4))
    # Seen once: a change (it may be a box ticked); in the same place again: flicker.
    assert first.outcome == window_settle.SETTLED and first.changes == 1 and first.noise >= 1
    saved = json.loads((world.tmp / "flicker.json").read_text())
    assert list(saved) == ["com.test.editor|window"]
    second = asyncio.run(blink(4))
    assert second.outcome == window_settle.UNCHANGED and second.changes == 0 and second.noise == 4
    assert not second.moved


def test_a_small_change_seen_once_is_a_change(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.02, ring.commit, [CARET])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.changes == 1 and result.noise == 0


def test_the_menu_bar_clock_and_another_windows_spinner_are_not_this_windows_change(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            for i in range(6):
                at(0.01 + 0.02 * i, ring.commit, [CLOCK, (150.0, 70.0, 6.0, 6.0)])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNCHANGED and result.changes == 0 and result.noise == 0
    assert result.waited_s < 0.6                             # the first-change bound, not the ceiling


def test_a_window_that_keeps_changing_is_still_changing_at_the_ceiling(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            for i in range(30):
                at(0.01 + 0.02 * i, ring.commit, [BIG])
            return await settler.settled(0.3)
    result = asyncio.run(go())
    assert result.outcome == window_settle.STILL_CHANGING and result.moved and "0.3s" in result.why


def test_nothing_at_all_is_unchanged_within_the_first_change_bound(world):
    async def go():
        _ring, _desk, armed = world.make()
        async with armed as settler:
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNCHANGED and 0.2 < result.waited_s < 0.6


def test_a_ceiling_shorter_than_the_first_change_bound_is_unchanged_without_a_reason(world):
    async def go():
        _ring, _desk, armed = world.make()
        async with armed as settler:
            return await settler.settled(0.05)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNCHANGED and result.why == ""


def test_a_lapped_ring_is_a_change_never_a_still_window(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            ring.lapped_after = 10
            at(0.02, ring.commit, [CLOCK])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.changes == 1


@pytest.mark.parametrize("state, outcome", [("closed", window_settle.WINDOW_CLOSED),
                                            ("minimized", window_settle.WINDOW_MINIMIZED),
                                            ("hidden", window_settle.WINDOW_HIDDEN),
                                            ("off_space", window_settle.WINDOW_OFF_SPACE)])
def test_the_window_closing_minimising_hiding_or_leaving_the_space_mid_settle_ends_it_at_once(world, state, outcome):
    world.verdict = types.SimpleNamespace(state=state, why=f"the window is {state}", frame=None)

    async def go():
        ring, desk, armed = world.make()
        async with armed as settler:
            ring.commit([BIG])                               # it was changing ...
            at(0.02, desk.fire, "window_closed")             # ... then the desktop said something
            return await settler.settled(5.0)
    result = asyncio.run(go())
    assert result.outcome == outcome and result.terminal and result.why == f"the window is {state}"
    assert result.waited_s < 0.2 and world.presence and world.presence[0].window_id == 7


def test_a_desk_event_whose_presence_cannot_be_told_keeps_watching(world):
    world.verdict = types.SimpleNamespace(state="unknown", why="", frame=None)

    async def go():
        ring, desk, armed = world.make()
        async with armed as settler:
            at(0.01, desk.fire, "space_changed")
            at(0.03, ring.commit, [BIG])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.changes == 1 and len(world.presence) == 1


def test_a_moved_window_is_a_change_and_is_followed_where_it_went(world):
    world.verdict = types.SimpleNamespace(state="present", why="", frame=(60, 30, 40, 20))

    async def go():
        ring, desk, armed = world.make()
        async with armed as settler:
            at(0.01, desk.fire, "window_moved")
            # Then a small region at the window's NEW place (pixels (130,70)-(132,80)), seen alone twice.
            at(0.03, ring.commit, [(130.0, 70.0, 2.0, 10.0)])
            at(0.05, ring.commit, [(130.0, 70.0, 2.0, 10.0)])
            return await settler.settled(3.0), settler.target.frame
    result, frame = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and frame == (60.0, 30.0, 40.0, 20.0)
    assert result.changes == 2 and result.noise == 1           # the move, the first sighting; then flicker


def test_the_same_frame_from_presence_is_not_a_move(world):
    world.verdict = types.SimpleNamespace(state="present", why="", frame=(10, 10, 40, 20))

    async def go():
        _ring, desk, armed = world.make()
        async with armed as settler:
            at(0.01, desk.fire, "window_moved")
            return await settler.settled(3.0)
    assert asyncio.run(go()).outcome == window_settle.UNCHANGED


def test_a_new_window_of_the_app_makes_the_whole_display_count(world):
    async def go():
        ring, desk, armed = world.make()
        async with armed as settler:
            at(0.01, desk.fire, "window_created")
            at(0.03, ring.commit, [CLOCK])                    # outside the old window: counted now
            at(0.05, ring.commit, [CLOCK])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.changes == 3


def test_a_change_of_scale_is_a_change_and_the_display_is_measured_again(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            before = len(world.sizes)
            at(0.01, ring.commit, [CLOCK])                    # 2x: outside
            world.points = (200.0, 100.0)                     # the display's resolution changed ...
            at(0.03, ring.commit, [CLOCK], source=(400, 200), scale=2.0)   # ... and the frame's pixels with it
            return await settler.settled(3.0), len(world.sizes) - before
    result, measured = asyncio.run(go())
    assert result.outcome == window_settle.SETTLED and result.changes == 1 and measured == 1


def test_a_change_of_backing_scale_alone_is_a_change(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.01, ring.commit, [CLOCK], scale=2.0)
            at(0.03, ring.commit, [CLOCK], scale=1.0)
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == 1


def test_the_stream_ending_mid_settle_ends_it(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            ring.commit([BIG])
            at(0.02, ring_commits.ended, RING, "the capture was stopped by the user")
            return await settler.settled(5.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.STREAM_ENDED and result.why == "the capture was stopped by the user"
    assert result.waited_s < 0.2


def test_timing_is_learned_per_app_and_role_and_used_once_there_is_enough(world):
    async def once(delay):
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(delay, ring.commit, [BIG])
            at(delay + 0.02, ring.commit, [BIG])
            return await settler.settled(3.0)
    for _ in range(3):
        assert asyncio.run(once(0.01)).outcome == window_settle.SETTLED
    learned = json.loads((world.tmp / "timing.json").read_text())
    assert set(learned) == {"com.test.editor|window|first_change", "com.test.editor|window|quiet"}
    assert learned["com.test.editor|window|first_change"]["count"] == 3
    # Learned: the first change comes within ~0.01 s, so a still window is called unchanged long
    # before the initial 0.25 s bound.
    async def still():
        _ring, _desk, armed = world.make()
        async with armed as settler:
            return await settler.settled(3.0)
    result = asyncio.run(still())
    assert result.outcome == window_settle.UNCHANGED and result.waited_s < 0.2


def test_a_target_is_keyed_by_bundle_and_role_or_its_pid():
    assert window_settle.Target(1, None, WINDOW, role="dialog", bundle="com.a").key == "com.a|dialog"
    assert window_settle.Target(9, None, WINDOW, role="").key == "pid:9|window"


# ------------------------------------------------------------------ arming
def test_nothing_to_watch_is_unwatchable_and_says_why(world):
    async def go():
        async with window_settle.arming(None, None) as settler:
            return settler.watchable, await settler.settled(1.0)
    watchable, result = asyncio.run(go())
    assert not watchable and result.outcome == window_settle.UNWATCHABLE and result.why


def test_a_ring_no_stream_here_writes_is_started_by_its_owner_or_unwatchable(world):
    started = []

    async def ensure():
        started.append(1)
        return True

    async def go(ensure_fn):
        source = window_settle.Source(ring=b"/jarvis_frame_bridge.nobody", display_id=1, origin=(0.0, 0.0),
                                      size_points=lambda: (1.0, 1.0), ensure=ensure_fn)
        target = window_settle.Target(42, 7, WINDOW)
        async with window_settle.arming(source, target, settings=SETTINGS, desk=Desk()) as settler:
            return await settler.settled(1.0)
    result = asyncio.run(go(ensure))
    assert started == [1] and result.outcome == window_settle.UNWATCHABLE and "nobody" in result.why

    async def failing():
        raise RuntimeError("no permission")
    assert asyncio.run(go(failing)).outcome == window_settle.UNWATCHABLE


def test_a_stream_started_by_its_owner_is_watched(world):
    async def go():
        ring = None

        async def ensure():
            nonlocal ring
            ring = Ring()
            source.reader = ring
            return True
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (100.0, 50.0),
                                      ensure=ensure)
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW), settings=SETTINGS,
                                        desk=Desk(), timing=world.timing, flicker=world.flicker) as settler:
            ring.commit([BIG])
            return await settler.settled(2.0)
    assert asyncio.run(go()).outcome == window_settle.SETTLED


def test_a_settle_that_cannot_be_armed_is_unwatchable_never_a_failed_action(world, monkeypatch):
    def broken():
        raise ValueError("vision_loop.settle is not in the policy")
    monkeypatch.setattr(window_settle, "policy", broken)

    async def go():
        ring = Ring()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (1.0, 1.0),
                                      reader=ring)
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW), desk=Desk()) as settler:
            return await settler.settled(1.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNWATCHABLE and "not in the policy" in result.why


def test_a_ring_that_cannot_be_read_is_unwatchable(world):
    async def go():
        ring_commits.opened(b"/jarvis_frame_bridge.unreadable")
        source = window_settle.Source(ring=b"/jarvis_frame_bridge.unreadable", display_id=1, origin=(0.0, 0.0),
                                      size_points=lambda: (1.0, 1.0))
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW), settings=SETTINGS,
                                        desk=Desk()) as settler:
            return await settler.settled(1.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNWATCHABLE and "cannot be read" in result.why


def test_arming_owns_a_desk_subscription_for_the_windows_app_and_lets_it_go(world, monkeypatch):
    from backend.core import window_presence
    entered, left = [], []

    class Owned:
        def __init__(self, pids):
            self.pids = pids
            self.changed = asyncio.Event()

        async def __aenter__(self):
            entered.append(self.pids)
            return self

        async def __aexit__(self, *_):
            left.append(self.pids)

        def take(self):
            return []
    monkeypatch.setattr(window_presence, "DeskEvents", Owned)

    async def go():
        ring = Ring()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (100.0, 50.0),
                                      reader=ring)
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW), settings=SETTINGS,
                                        timing=world.timing, flicker=world.flicker) as settler:
            ring.commit([BIG])
            await settler.settled(1.0)
    asyncio.run(go())
    assert entered == [[42]] and left == [[42]]


# ------------------------------------------------------------------ the flicker book
def test_the_flicker_book_keeps_the_most_seen_places_and_survives_a_bad_file(tmp_path):
    path = tmp_path / "f.json"
    book = window_settle.FlickerBook(path)
    for i in range(6):
        book.note("k", (float(i * 10), 0.0, 1.0, 5.0), 2 + i, 0.5, 3)
    book.note("k", (50.0, 0.0, 1.0, 5.0), 9, 0.5, 3)              # the same place: hits raised, not added
    book.save()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    again = window_settle.FlickerBook(path)
    assert again.known("k", (50.0, 0.0, 1.0, 5.0), 0.5, 2) and again.known("k", (30.0, 0.0, 1.0, 5.0), 0.5, 2)
    assert not again.known("k", (0.0, 0.0, 1.0, 5.0), 0.5, 2)       # evicted: the least seen
    assert not again.known("k", (50.0, 0.0, 1.0, 5.0), 0.5, 10)     # not seen often enough
    assert not again.known("other", (50.0, 0.0, 1.0, 5.0), 0.5, 2)
    path.write_text("{not json")
    assert window_settle.FlickerBook(path)._places == {}
    path.write_text(json.dumps({"k": [[1, 2, 3], "x", [1, 2, 3, 4, 5]]}))
    assert window_settle.FlickerBook(path)._places == {"k": [[1.0, 2.0, 3.0, 4.0, 5.0]]}


def test_what_is_learned_that_cannot_be_written_is_not_a_failure(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    book = window_settle.FlickerBook(blocker / "f.json")             # its directory is a file
    book.note("k", (0.0, 0.0, 1.0, 1.0), 2, 0.5, 3)
    book.save()                                                     # said in the log, never raised


def test_the_learned_stores_live_in_state_dirs_once_per_process(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_WINDOW_SETTLE_STATE_DIR", str(tmp_path / "s"))
    window_settle.reset_for_tests()
    assert window_settle._timing() is window_settle._timing()
    assert window_settle._flicker() is window_settle._flicker()
    assert window_settle._flicker().path == tmp_path / "s" / "window_flicker.json"
    assert window_settle._timing().path == tmp_path / "s" / "window_settle_timing.json"
    monkeypatch.delenv("JARVIS_WINDOW_SETTLE_STATE_DIR")
    from backend.core import state_dirs
    assert window_settle._state_dir() == state_dirs.get().data_dir / "vision"
    window_settle.reset_for_tests()


# ------------------------------------------------------------------ ring_commits
def test_ring_commits_wakes_waiters_on_a_commit_and_on_the_end():
    async def go():
        ring_commits.reset_for_tests()
        assert ring_commits.watch(RING) is None
        ring_commits.woke(RING)                                  # no tap: nothing happens
        ring_commits.opened(RING)
        watch = ring_commits.watch(RING)
        first = watch.waiter(watch.generation)
        assert not first.done()
        ring_commits.woke(RING)
        await asyncio.wait_for(first, 1.0)
        assert watch.generation == 1 and watch.waiter(0).done()       # already newer: done at once
        second = watch.waiter(watch.generation)
        ring_commits.ended(RING, "")
        await asyncio.wait_for(second, 1.0)
        assert watch.ended == "the stream ended" and ring_commits.watch(RING) is None
        assert watch.waiter(watch.generation).done()                   # ended: never waits again
        ring_commits.ended(RING, "twice")                              # gone: nothing happens
        cancelled = ring_commits.Watch(RING, ring_commits._Tap()).waiter(0)
        cancelled.cancel()
        await asyncio.sleep(0)
    asyncio.run(go())


# ------------------------------------------------------------------ the desk and the app
def test_desk_events_hand_over_the_kinds_since_the_last_take(monkeypatch):
    from backend.core import desktop_watch, window_presence

    class Watch:
        def __init__(self):
            self.subs = []

        def subscribe(self, cb):
            self.subs.append(cb)
            return lambda: self.subs.remove(cb)

        async def watch_app(self, pid):
            return True

        async def unwatch_app(self, pid):
            return True
    watch = Watch()
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: watch)

    async def go():
        async with window_presence.DeskEvents([42]) as desk:
            for kind, pid in [("window_moved", 42), ("window_moved", 7), ("space_changed", None)]:
                watch.subs[0](types.SimpleNamespace(kind=kind, detail={"pid": pid}))
            assert desk.changed.is_set()
            kinds = desk.take()
            return kinds, desk.changed.is_set(), desk.take(), len(watch.subs)
    kinds, still_set, again, subs = asyncio.run(go())
    assert kinds == ["window_moved", "space_changed"] and not still_set and again == [] and subs == 1
    assert watch.subs == []


def test_bundle_of_asks_launch_services_by_pid(monkeypatch):
    import sys
    from backend.ghost_hands import running_apps
    apps = {7: types.SimpleNamespace(bundleIdentifier=lambda: "Com.Apple.TextEdit")}
    fake = types.SimpleNamespace(NSRunningApplication=types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: apps.get(pid)))
    monkeypatch.setitem(sys.modules, "AppKit", fake)
    assert running_apps.bundle_of(7) == "com.apple.textedit"
    assert running_apps.bundle_of(8) == "" and running_apps.bundle_of(0) == "" and running_apps.bundle_of(-1) == ""
    apps[9] = types.SimpleNamespace(bundleIdentifier=lambda: None)
    assert running_apps.bundle_of(9) == ""


# ------------------------------------------------------------------ the lean loop's source
def test_the_lean_loop_watches_its_windows_settle_on_the_main_display_stream(monkeypatch):
    import sys
    from backend.vision import lean_loop
    from backend.vision.shm_frame_reader import SHM_NAME
    from backend.vision.vision_activator import VisionActivator
    sizes = iter([(1512.0, 982.0), (3024.0, 1964.0)])

    def bounds(_display):
        width, height = next(sizes)
        return types.SimpleNamespace(size=types.SimpleNamespace(width=width, height=height))
    quartz = types.SimpleNamespace(CGMainDisplayID=lambda: 69733382, CGDisplayBounds=bounds)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    monkeypatch.setattr(sys, "platform", "darwin")
    loop = types.SimpleNamespace(_settle_from=None)
    source = lean_loop.LeanVisionLoop.settle_source(loop)
    assert source.ring == SHM_NAME and source.display_id == 69733382 and source.origin == (0.0, 0.0)
    assert source.ensure == VisionActivator.get_instance().ensure_vision
    assert source.size_points() == (1512.0, 982.0) and source.size_points() == (3024.0, 1964.0)   # read NOW
    assert lean_loop.LeanVisionLoop.settle_source(loop) is source                             # made once
    monkeypatch.setattr(sys, "platform", "win32")
    assert lean_loop.LeanVisionLoop.settle_source(types.SimpleNamespace(_settle_from=None)) is None


def test_the_lean_loops_source_names_display_zero_when_quartz_cannot_say(monkeypatch):
    import sys
    from backend.vision import lean_loop
    monkeypatch.setitem(sys.modules, "Quartz", None)                 # import fails
    monkeypatch.setattr(sys, "platform", "darwin")
    source = lean_loop.LeanVisionLoop.settle_source(types.SimpleNamespace(_settle_from=None))
    assert source.display_id == 0


def test_the_outcomes_are_said_in_these_words():
    """The loop's log and the step's record carry these words (Acted.settle)."""
    assert (window_settle.SETTLED, window_settle.UNCHANGED, window_settle.STILL_CHANGING, window_settle.WINDOW_CLOSED,
            window_settle.WINDOW_MINIMIZED, window_settle.WINDOW_HIDDEN, window_settle.WINDOW_OFF_SPACE,
            window_settle.STREAM_ENDED, window_settle.UNWATCHABLE) == (
        "settled", "unchanged", "still_changing", "window_closed", "window_minimized", "window_hidden",
        "window_off_space", "stream_ended", "unwatchable")
    assert window_settle.TERMINAL == {"window_closed", "window_minimized", "window_hidden", "window_off_space",
                                      "stream_ended"}
    assert (window_settle.NOTHING, window_settle.NOISE, window_settle.CHANGE) == ("nothing", "noise", "change")


# ------------------------------------------------------------------ edges (pinned by mutation testing)
def test_every_exported_name_is_there():
    assert all(hasattr(window_settle, name) for name in window_settle.__all__)
    assert {"arming", "Settler", "Target", "Source", "in_window", "policy", "TERMINAL"} <= set(window_settle.__all__)


def test_the_policy_accepts_its_exact_boundaries_and_refuses_just_past_them(monkeypatch):
    from backend.core import policy_file
    edge = dict(SETTINGS, flicker_overlap=1.0, flicker_max_per_window=1, learned_min_samples=1, flicker_repeats=2)
    monkeypatch.setattr(policy_file, "section", lambda _name: {"settle": edge})
    assert window_settle.policy() == edge
    for key, value in [("flicker_overlap", 1.01), ("flicker_max_window_fraction", 0.0)]:
        monkeypatch.setattr(policy_file, "section", lambda _name, k=key, v=value: {"settle": dict(SETTINGS, **{k: v})})
        with pytest.raises(ValueError, match="malformed"):
            window_settle.policy()


def test_a_settled_answer_is_fixed_and_says_nothing_it_was_not_told():
    import dataclasses
    plain = window_settle.Settled("settled")
    assert (plain.why, plain.moved, plain.waited_s, plain.changes, plain.noise, plain.terminal) == \
        ("", False, 0.0, 0, 0, False)
    with pytest.raises(dataclasses.FrozenInstanceError):
        plain.outcome = "x"  # type: ignore[misc]


def test_the_projection_is_asymmetric_in_x_and_y_and_offset_by_the_displays_origin():
    # A second display whose top-left is (1000, -100) in global points, 300 x 100 points as 600 x 200 pixels.
    g = CaptureGeometry(display_id=2, origin=(1000.0, -100.0), size=(300.0, 100.0), pixels=(600, 200))
    window = (1050.0, -80.0, 100.0, 40.0)                    # pixels (100, 40)-(300, 120)
    kind, rects = window_settle.in_window(change(1, [(110.0, 50.0, 2.0, 6.0)], source=(600, 200)), g, window, 0.01)
    assert kind == window_settle.NOISE and rects == [(5.0, 5.0, 1.0, 3.0)]
    # Above the window (y 30 < 40) but within its x span: outside.
    assert window_settle.in_window(change(1, [(110.0, 30.0, 2.0, 6.0)], source=(600, 200)), g, window, 0.01)[0] \
        == window_settle.NOTHING
    # Left of the window (x 90 < 100) but within its y span: outside.
    assert window_settle.in_window(change(1, [(90.0, 50.0, 6.0, 2.0)], source=(600, 200)), g, window, 0.01)[0] \
        == window_settle.NOTHING
    # Crossing the left edge: only the part inside counts.
    kind, rects = window_settle.in_window(change(1, [(96.0, 50.0, 8.0, 2.0)], source=(600, 200)), g, window, 0.01)
    assert rects == [(0.0, 5.0, 2.0, 1.0)]
    # Crossing the top edge.
    kind, rects = window_settle.in_window(change(1, [(150.0, 36.0, 2.0, 8.0)], source=(600, 200)), g, window, 0.01)
    assert rects == [(25.0, 0.0, 1.0, 2.0)]


def test_overlap_in_one_axis_only_is_no_overlap_and_tiny_rects_overlap_themselves():
    assert window_settle.overlap((0, 0, 1, 1), (0, 5, 1, 1)) == 0.0
    assert window_settle.overlap((0, 0, 1, 1), (5, 0, 1, 1)) == 0.0
    assert window_settle.overlap((0, 0, 0.5, 0.5), (0, 0, 0.5, 0.5)) == 1.0
    assert window_settle.overlap((0, 0, 4, 1), (0, 0, 1, 4)) == pytest.approx(1 / 7)


def test_changes_the_window_made_before_the_action_are_not_the_actions(world):
    async def go():
        ring, _desk, armed = world.make()
        ring.commit([BIG])
        ring.commit([BIG])                                    # before arming: not this action's
        async with armed as settler:
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.UNCHANGED and result.changes == 0


@pytest.mark.parametrize("rect, changes", [(CLOCK, 0), (CARET, 1)])
def test_a_ring_written_smaller_than_delivered_is_projected_in_the_delivered_pixels(world, rect, changes):
    """The ring holds 100 x 50 but the source delivered 200 x 100: its regions
    are in the latter (the caret's pixels (30, 30) are points (15, 15), inside
    the window; read at the ring's size they would be below it)."""
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            ring.frames.append(FrameChange(1, True, True, False, (rect,), (100, 50), (200, 100), 2.0))
            ring_commits.woke(RING)
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == changes


def test_after_a_change_of_scale_the_next_frames_are_judged_normally(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.01, ring.commit, [CLOCK])
            at(0.02, ring.commit, [CLOCK], source=(400, 200))
            for i in range(3):
                at(0.03 + 0.01 * i, ring.commit, [CLOCK], source=(400, 200))
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == 1


def test_a_scale_first_said_after_an_unsaid_one_is_not_a_change_of_scale(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.01, ring.commit, [CLOCK], scale=0.0)
            at(0.02, ring.commit, [CLOCK], scale=2.0)
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == 0


@pytest.mark.parametrize("points", [(0.0, 50.0), (100.0, 0.0)])
def test_a_display_of_unknown_size_counts_every_change_as_the_windows(world, points):
    world.points = points

    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.01, ring.commit, [CLOCK])
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == 1


def test_a_frame_of_no_size_counts_as_a_change(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            ring.frames.append(FrameChange(1, True, True, False, (CLOCK,), (0, 0), (0, 0), 2.0))
            ring_commits.woke(RING)
            return await settler.settled(3.0)
    assert asyncio.run(go()).changes == 1


def test_the_desktops_word_wakes_the_wait_itself(world):
    """Closed 0.02 s in, with nothing else to wake it before 0.5 s."""
    world.verdict = types.SimpleNamespace(state="closed", why="closed", frame=None)
    slow = dict(SETTINGS, first_change_initial_s=0.5, quiet_initial_s=0.5)

    async def go():
        _ring, desk, armed = world.make(settings=slow)
        async with armed as settler:
            at(0.02, desk.fire, "window_closed")
            return await settler.settled(5.0)
    result = asyncio.run(go())
    assert result.outcome == window_settle.WINDOW_CLOSED and result.waited_s < 0.2


@pytest.mark.parametrize("how", ["closed", "ended", "ceiling"])
def test_what_was_learned_is_kept_however_the_settle_ends(world, how):
    world.verdict = types.SimpleNamespace(state="closed", why="", frame=None)

    async def go():
        ring, desk, armed = world.make()
        async with armed as settler:
            ring.commit([BIG])
            at(0.01, ring.commit, [BIG])
            if how == "closed":
                at(0.02, desk.fire, "window_closed")
            elif how == "ended":
                at(0.02, ring_commits.ended, RING, "gone")
            else:
                for i in range(10):
                    at(0.02 + 0.01 * i, ring.commit, [BIG])
            return await settler.settled(0.08 if how == "ceiling" else 3.0)
    asyncio.run(go())
    kept = json.loads((world.tmp / "timing.json").read_text())
    assert kept["com.test.editor|window|first_change"]["count"] == 1 and kept["com.test.editor|window|quiet"]["count"]


def test_first_change_and_quiet_are_learned_as_what_they_are(world):
    async def go():
        ring, _desk, armed = world.make()
        async with armed as settler:
            at(0.08, ring.commit, [BIG])
            at(0.10, ring.commit, [BIG])
            return await settler.settled(3.0)
    asyncio.run(go())
    kept = json.loads((world.tmp / "timing.json").read_text())
    assert 0.06 < kept["com.test.editor|window|first_change"]["mean"] < 0.2
    assert 0.0 < kept["com.test.editor|window|quiet"]["mean"] < 0.1


def test_flicker_needs_as_many_sightings_as_the_policy_says(world):
    three = dict(SETTINGS, flicker_repeats=3)

    async def go():
        ring, _desk, armed = world.make(settings=three)
        async with armed as settler:
            for i in range(3):
                at(0.02 + 0.03 * i, ring.commit, [CARET])
            return await settler.settled(3.0)
    result = asyncio.run(go())
    assert result.changes == 2 and result.noise == 1               # first two: changes; the third: flicker


def test_the_log_says_how_many_changes_and_why(world, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.window_settle")

    async def go(n, max_s):
        ring, _desk, armed = world.make()
        async with armed as settler:
            for i in range(n):
                at(0.01 * (i + 1), ring.commit, [BIG])
            return await settler.settled(max_s)
    asyncio.run(go(1, 3.0))
    asyncio.run(go(30, 0.1))
    said = [r.getMessage() for r in caplog.records]
    assert any(m.startswith("[WindowSettle] com.test.editor|window: settled after") and "(1 change, 0 flicker)" in m
               and m.endswith(")") for m in said)
    assert any("still_changing" in m and "changes, 0 flicker): 0.1s passed" in m for m in said)


def test_a_settler_without_a_target_or_a_watch_is_unwatchable_in_these_words():
    no_target = window_settle.Settler(None, None, watch=types.SimpleNamespace(generation=0))
    assert not no_target.watchable
    result = asyncio.run(no_target.settled(1.0))
    assert result.why == "no capture stream in this process sees the window"
    assert not window_settle.Settler(None, window_settle.Target(1, None, WINDOW)).watchable


def test_arming_without_a_target_is_unwatchable_and_says_why(world):
    async def go():
        ring = Ring()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (1.0, 1.0),
                                      reader=ring)
        async with window_settle.arming(source, None, settings=SETTINGS) as settler:
            return await settler.settled(1.0)
    result = asyncio.run(go())
    assert result.why == "no capture stream or no target window to watch"


def test_a_stream_already_here_is_not_started_again(world):
    called = []

    async def ensure():
        called.append(1)
        return True

    async def go():
        ring = Ring()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (100.0, 50.0),
                                      reader=ring, ensure=ensure)
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW), settings=SETTINGS, desk=Desk(),
                                        timing=world.timing, flicker=world.flicker) as settler:
            return settler.watchable
    assert asyncio.run(go()) and called == []


def test_arming_uses_the_learned_stores_in_state_dirs_by_default(world):
    async def go():
        ring = Ring()
        source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (100.0, 50.0),
                                      reader=ring)
        async with window_settle.arming(source, window_settle.Target(42, 7, WINDOW, bundle="b"), settings=SETTINGS,
                                        desk=Desk()) as settler:
            ring.commit([BIG])
            return await settler.settled(2.0)
    assert asyncio.run(go()).outcome == window_settle.SETTLED
    assert (world.tmp / "window_settle_timing.json").exists() and (world.tmp / "window_flicker.json").exists()


def test_the_ring_is_opened_once_per_source(monkeypatch):
    from backend.vision import shm_frame_reader
    opened = []

    class Reader:
        def __init__(self, name):
            opened.append(name)
            self.last_error = ""

        def open(self):
            return True
    monkeypatch.setattr(shm_frame_reader, "ShmFrameReader", Reader)
    source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (1.0, 1.0))
    first, _ = window_settle._reader_for(source)
    again, _ = window_settle._reader_for(source)
    assert first is again and opened == [RING]


def test_the_windows_presence_is_asked_of_the_worker_by_pid_and_window(monkeypatch):
    from backend.core import window_presence
    from backend.ghost_hands import silent_actuator
    asked = []

    async def of(actuator, **kw):
        asked.append((actuator, kw))
        return "verdict"
    monkeypatch.setattr(window_presence, "of", of)
    monkeypatch.setattr(silent_actuator.SilentActuator, "get_instance", classmethod(lambda cls: "worker"))
    got = asyncio.run(window_settle._presence_now(window_settle.Target(42, 7, (1.5, 2.0, 30.0, 40.0))))
    assert got == "verdict"
    assert asked == [("worker", {"pid": 42, "app": "", "window_id": 7, "frame": (1, 2, 30, 40)})]


def test_the_flicker_book_raises_a_places_count_and_writes_into_a_new_directory_twice(tmp_path):
    path = tmp_path / "new" / "deeper" / "f.json"
    book = window_settle.FlickerBook(path)
    book.note("k", (0.0, 0.0, 1.0, 5.0), 2, 0.5, 3)
    book.save()
    book.note("k", (0.0, 0.0, 1.0, 5.0), 9, 0.5, 3)
    book.save()                                                    # the directory exists now: written again
    again = window_settle.FlickerBook(path)
    assert again.known("k", (0.0, 0.0, 1.0, 5.0), 0.5, 9) and not again.known("k", (0.0, 0.0, 1.0, 5.0), 0.5, 10)


def test_overlap_reads_each_rects_width_and_height_on_its_own_axis():
    assert window_settle.overlap((0, 0, 4, 2), (0, 0, 4, 2)) == 1.0
    assert window_settle.overlap((0, 0, 2, 4), (0, 0, 2, 4)) == 1.0
    assert window_settle.overlap((0, 0, 4, 2), (2, 0, 4, 2)) == pytest.approx(4 / 12)


def test_a_display_one_point_wide_is_still_projected():
    from backend.vision.window_settle import _Projection
    source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0), size_points=lambda: (1.0, 1.0))
    assert _Projection(source, (1.0, 1.0)).geometry(change(1, [], source=(2, 2))) is not None


def test_every_name_the_changed_modules_export_is_there():
    from backend.core import window_presence
    from backend.ghost_hands import running_apps
    from backend.vision import shm_frame_reader
    for module in (ring_commits, shm_frame_reader, window_presence, running_apps):
        assert all(hasattr(module, name) for name in module.__all__), module.__name__
    assert {"Signal", "Watch", "ended", "opened", "watch", "woke", "reset_for_tests"} == set(ring_commits.__all__)
    assert {"FrameChange", "FrameChanges"} <= set(shm_frame_reader.__all__)
    assert "DeskEvents" in window_presence.__all__ and "bundle_of" in running_apps.__all__


def test_a_waiter_that_is_cancelled_or_done_leaves_the_tap_and_a_reset_wakes_the_rest():
    async def go():
        ring_commits.reset_for_tests()
        ring_commits.opened(RING)
        watch = ring_commits.watch(RING)
        gone = watch.waiter(0)
        gone.cancel()
        await asyncio.sleep(0)
        left_after_cancel = len(watch._tap.waiters)
        pending = watch.waiter(0)
        ring_commits.reset_for_tests()
        return left_after_cancel, pending.done(), ring_commits.watch(RING)
    left, woken, after = asyncio.run(go())
    assert left == 0 and woken and after is None
    with pytest.raises(Exception):
        ring_commits.Watch(RING, ring_commits._Tap()).ring = b"x"          # type: ignore[misc]


def test_a_frame_change_says_only_what_it_was_told():
    import dataclasses
    plain = FrameChange(1, True, True, False, (), (2, 2), (2, 2))
    assert (plain.scale_factor, plain.content_scale, plain.status_given, plain.status) == (0.0, 0.0, False, 0)
    with pytest.raises(dataclasses.FrozenInstanceError):
        plain.counter = 2  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        FrameChanges(0, False, ()).counter = 1  # type: ignore[misc]


def test_desk_events_without_a_desktop_watch_hear_nothing_and_let_go_cleanly(monkeypatch):
    import sys
    import backend.core
    from backend.core import window_presence
    monkeypatch.setitem(sys.modules, "backend.core.desktop_watch", None)        # import fails ...
    monkeypatch.delattr(backend.core, "desktop_watch", raising=False)           # ... not found on the package

    async def go():
        desk = window_presence.DeskEvents([42])
        entered = await desk.__aenter__()
        await desk.__aexit__(None, None, None)
        return entered is desk, desk.take()
    assert asyncio.run(go()) == (True, [])


def test_bundle_of_asks_for_any_real_pid(monkeypatch):
    import sys
    from backend.ghost_hands import running_apps
    fake = types.SimpleNamespace(NSRunningApplication=types.SimpleNamespace(
        runningApplicationWithProcessIdentifier_=lambda pid: types.SimpleNamespace(bundleIdentifier=lambda: "x.y")))
    monkeypatch.setitem(sys.modules, "AppKit", fake)
    assert running_apps.bundle_of(1) == "x.y" and running_apps.bundle_of(0) == "" and running_apps.bundle_of(-1) == ""
