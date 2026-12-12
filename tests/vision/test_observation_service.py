"""The kernel observing JARVIS's own display while it streams, and the structure-only ledger O+V reads.

Ferrari PR2-5b (the Senses -> O+V design of 2026-11-28, section 4 "Sight",
safeguard 1). ``observation_service`` sleeps on the streams of the ghost
display and on each stream's commits -- never a poll, never a stream of its
own -- and observes each standing window once per frame under the memory
authority; ``observation_ledger`` keeps each observation as structure only,
in the runtime's own owner-only ledger, for a reader in another process.

Nothing real is captured or read: the streams, the window server, the
observer and the memory authority are stand-ins; the ledger writes to
tmp_path.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import types
from pathlib import Path

import pytest

from backend.core import frame_gate as fg
from backend.core import ghost_sight, policy_file
from backend.vision import observation_ledger as ledger
from backend.vision import observation_service as svc
from backend.vision import ring_commits
from backend.vision.shm_frame_reader import ring_name

GHOST_ID = 21


# ------------------------------------------------------------------ stand-ins
def _verdict(allowed=True, reason=fg.Reason.ALLOWED):
    return fg.MaskGateVerdict(allowed, reason, "vision_sensor", "strict", ("tainted_fields",), "")


def _observation(window_id=4411, *, mark=(1, 7), allowed=True, reason=fg.Reason.ALLOWED, text="build ok",
                 frame=None, said=None, at=1000.0):
    return types.SimpleNamespace(trust_level="untrusted_screen_observation", verdict=_verdict(allowed, reason),
                                 display_id=GHOST_ID, stream_generation=mark[0], content_seq=mark[1],
                                 settled_signature=mark, window_id=window_id, bundle_id="com.apple.Terminal",
                                 at=at, text=text, text_redacted=False, retained_frame_path=frame,
                                 retained_text_path=said, tier2_eligible=allowed)


def _window(wid, frame, *, display=GHOST_ID, pid=812, reachable=True, minimized=False, root=True):
    return types.SimpleNamespace(id=wid, display_id=display, reachable=reachable, minimized=minimized, root=root,
                                 pid=pid, frame=frame)


class Observer:
    """Stands in for ghost_observation.Observer: one observation per
    (window, frame) unless told otherwise."""

    def __init__(self, mark=(1, 7)):
        self.mark, self.asked, self.fail_for = mark, [], set()

    async def observe(self, display_id, window, *, after=None):
        self.asked.append((display_id, window, after))
        if window.window_id in self.fail_for:
            raise RuntimeError("the window's read failed")
        if after == self.mark:
            return None
        reason = fg.Reason.WINDOW_COVERED if window.covered else fg.Reason.ALLOWED
        return _observation(window.window_id, mark=self.mark, allowed=not window.covered, reason=reason)


@pytest.fixture
def world(monkeypatch):
    """The process's streams of JARVIS's display (stand-in registry), its
    commits (the real ring_commits taps), the window server, and a fit
    memory authority."""
    ring_commits.reset_for_tests()
    ghost_sight.reset_for_tests()
    svc.reset_for_tests()
    state = types.SimpleNamespace(running=(), windows=[], strained="", kept=[], truth_asked=0)
    monkeypatch.setattr(ghost_sight, "running", lambda: tuple(state.running))

    async def truth(timeout_s):
        state.truth_asked += 1
        return types.SimpleNamespace(windows=list(state.windows))

    async def strained():
        return state.strained

    async def keep(observation):
        state.kept.append(observation)
        return True
    state.truth, state.strained_fn, state.keep = truth, strained, keep
    yield state
    ring_commits.reset_for_tests()
    ghost_sight.reset_for_tests()
    svc.reset_for_tests()


def _service(world, observer=None):
    return svc.ObservationService(observer=observer or Observer(), keep=world.keep, truth=world.truth,
                                  strained=world.strained_fn, bundle_of=lambda pid: "com.apple.terminal")


def _start_stream(world, display_id=GHOST_ID):
    ring_commits.opened(ring_name(display_id))
    world.running = (display_id,)
    ghost_sight._CHANGED.tell()


def _end_stream(world, display_id=GHOST_ID):
    world.running = ()
    ring_commits.ended(ring_name(display_id), "stopped")
    ghost_sight._CHANGED.tell()


async def _until(condition, *, budget_s=2.0):
    """Waited for on evidence, at most *budget_s*; FAILS when it never came
    (a wait that times out quietly would let a test pass on nothing)."""
    from backend.core.adaptive_poll import until

    async def met():
        return True if condition() else None
    assert await until(met, budget_s=budget_s, first_pause_s=0.001), "the condition was never met"


# ------------------------------------------------------------------ the ledger: structure only, owner-only, bounded
@pytest.fixture
def kept_ledger(monkeypatch, tmp_path):
    from backend.core import state_dirs
    monkeypatch.setattr(state_dirs, "get", lambda: types.SimpleNamespace(data_dir=tmp_path))
    ledger.reset_for_tests()
    yield tmp_path
    ledger.reset_for_tests()


def test_the_ledger_lives_beside_the_retention_folder_it_names_files_in(kept_ledger):
    assert ledger.ledger_path() == kept_ledger / "vision" / "observations.json"


def test_an_entry_is_structure_only_never_text_and_names_only_files_in_the_folder(kept_ledger):
    root = kept_ledger / "vision" / "observations"
    seen = _observation(frame=str(root / "21-4411-1-7-1.png"), said=str(root / "21-4411-1-7-1.txt"),
                        text="password hunter2 in a build log")
    from backend.core.run_id import RUN
    entry = ledger.entry_of(seen, root=root)
    assert entry == {"at": 1000.0, "session": RUN, "trust_level": "untrusted_screen_observation", "display_id": 21,
                     "stream_generation": 1, "content_seq": 7, "window_id": 4411, "bundle_id": "com.apple.Terminal",
                     "allowed": True, "reason": "allowed", "caller": "vision_sensor", "profile": "strict",
                     "text_redacted": False, "text_chars": 31, "frame_file": "21-4411-1-7-1.png",
                     "text_file": "21-4411-1-7-1.txt", "tier2_eligible": True,
                     "turn": None}                                       # observed for no spoken turn
    assert "hunter2" not in json.dumps(entry)
    elsewhere = _observation(frame="/etc/passwd", said=str(root / "sub" / "x.txt"))
    named = ledger.entry_of(elsewhere, root=root)
    assert named["frame_file"] is None and named["text_file"] is None          # never a path outside the folder
    blank = ledger.entry_of(_observation(window_id=None, text=""), root=root)
    assert blank["window_id"] is None and blank["text_chars"] == 0 and blank["frame_file"] is None


def test_an_observation_is_kept_owner_only_and_read_back(kept_ledger):
    assert asyncio.run(ledger.keep(_observation(at=__import__("time").time()))) is True
    path = ledger.ledger_path()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    data = json.loads(path.read_text())
    assert data["schema"] == ledger.SCHEMA == "ghost_observations.1" and len(data["records"]) == 1   # O+V reads it
    assert [r["window_id"] for r in ledger.records()] == [4411]


def test_the_ledger_is_held_to_the_policys_bounds(kept_ledger, monkeypatch):
    real = policy_file.section

    def section(name):
        found = dict(real(name))
        if name == "vision_egress":
            found["observation"] = dict(found["observation"], ledger={"max_records": 2, "max_age_s": 60})
        return found
    monkeypatch.setattr(policy_file, "section", section)
    now = __import__("time").time()
    for at in (now - 120, now - 3, now - 2, now - 1):
        assert ledger.keep_now(_observation(at=at)) in (True,)
    assert [r["at"] for r in ledger.records(now)] == [now - 2, now - 1]       # the oldest out, the stale gone


@pytest.mark.parametrize("declared", [
    None, "x", {"max_records": 0, "max_age_s": 1}, {"max_records": 10, "max_age_s": -1},
    {"max_records": True, "max_age_s": 1}, {"max_records": 2.5, "max_age_s": 1}, {"max_age_s": 1},
])
def test_without_valid_bounds_nothing_is_kept(kept_ledger, monkeypatch, declared, caplog):
    real = policy_file.section

    def section(name):
        found = dict(real(name))
        if name == "vision_egress":
            observation = dict(found["observation"])
            observation.pop("ledger", None)
            if declared is not None:
                observation["ledger"] = declared
            found["observation"] = observation
        return found
    monkeypatch.setattr(policy_file, "section", section)
    assert ledger.bounds() is None
    assert ledger.keep_now(_observation()) is False and not ledger.ledger_path().exists()
    ledger.bounds()
    assert sum("no observation is kept" in r.getMessage() for r in caplog.records) == 1   # said once


def test_the_shipped_bounds_are_read_whole():
    found = ledger.bounds()
    assert found is not None and found["max_records"] > 0 and found["max_age_s"] > 0
    assert isinstance(found["max_records"], int)


def test_keeping_never_raises_on_something_that_is_not_an_observation(kept_ledger):
    assert ledger.keep_now(object()) is False
    assert asyncio.run(ledger.keep(object())) is False


def test_a_keep_cancelled_midway_is_still_written(kept_ledger, monkeypatch):
    import threading
    gate = threading.Event()
    real = ledger.keep_now

    def slow(observation, **kept):
        gate.wait(2.0)
        return real(observation, **kept)
    monkeypatch.setattr(ledger, "keep_now", slow)

    async def go():
        task = asyncio.ensure_future(ledger.keep(_observation(at=__import__("time").time())))
        await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.set()
        await _until(lambda: not ledger._PENDING)
    asyncio.run(go())
    assert len(ledger.records()) == 1                                         # the write was held until done


# ------------------------------------------------------------------ the service's policy
@pytest.mark.parametrize("declared, why", [
    (None, "is not in the policy"), ({"enabled": "yes", "truth_timeout_s": 1}, "enabled is not yes or no"),
    ({"enabled": True, "truth_timeout_s": 0}, "truth_timeout_s"), ({"enabled": True, "truth_timeout_s": True},
                                                                  "truth_timeout_s"),
    ({"enabled": True}, "truth_timeout_s"),
])
def test_the_service_is_off_without_a_valid_declaration_and_says_so_once(monkeypatch, caplog, declared, why):
    svc.reset_for_tests()
    real = policy_file.section

    def section(name):
        found = dict(real(name))
        if name == "vision_egress":
            observation = dict(found["observation"])
            observation.pop("service", None)
            if declared is not None:
                observation["service"] = declared
            found["observation"] = observation
        return found
    monkeypatch.setattr(policy_file, "section", section)
    assert svc.service_settings() is None and svc.service_settings() is None
    said = [r.getMessage() for r in caplog.records if "nothing is observed" in r.getMessage()]
    assert len(said) == 1 and why in said[0]


def test_the_shipped_service_policy_is_read():
    svc.reset_for_tests()
    found = svc.service_settings()
    assert found is not None and found.enabled is True and found.truth_timeout_s > 0


# ------------------------------------------------------------------ which windows are observed
def test_only_standing_shown_placed_windows_on_that_display_are_observed_and_overlaps_are_told():
    windows = [_window(1, (1440, 0, 400, 300)), _window(2, (1700, 100, 300, 300)),     # these two overlap
               _window(3, (2400, 0, 200, 200)),                                       # alone
               _window(4, (2400, 0, 200, 200), display=1),                            # another display
               _window(5, (1440, 0, 10, 10), reachable=False), _window(6, (1440, 0, 10, 10), minimized=True),
               _window(7, (1440, 0, 10, 10), root=False), _window(8, (1440, 0, 10, 10), pid=None),
               _window(9, None)]
    found = svc.windows_on(types.SimpleNamespace(windows=windows), GHOST_ID)
    assert [(w.id, covered) for w, covered in found] == [(1, True), (2, True), (3, False)]
    assert svc.windows_on(None, GHOST_ID) == [] and svc.windows_on(types.SimpleNamespace(windows=None), 1) == []


def test_windows_that_only_touch_do_not_overlap():
    side_by_side = [_window(1, (0, 0, 100, 100)), _window(2, (100, 0, 100, 100))]
    assert [c for _, c in svc.windows_on(types.SimpleNamespace(windows=side_by_side), GHOST_ID)] == [False, False]


# ------------------------------------------------------------------ following the streams
def test_nothing_is_followed_or_read_while_no_stream_runs(world):
    observer = Observer()

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return service
    service = asyncio.run(go())
    assert observer.asked == [] and world.truth_asked == 0 and service.snapshot()["following"] == []


def test_a_stream_is_followed_from_its_start_and_each_window_observed_once_per_frame(world):
    observer = Observer()
    world.windows = [_window(4411, (1440, 0, 400, 300)), _window(4412, (2000, 0, 200, 200))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 2)
        ring_commits.woke(ring_name(GHOST_ID))                     # a commit, but the same frame: nothing new
        await _until(lambda: len(observer.asked) == 4)
        observer.mark = (1, 8)                                     # a new frame
        ring_commits.woke(ring_name(GHOST_ID))
        await _until(lambda: len(world.kept) == 4)
        snapshot = service.snapshot()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return snapshot
    snapshot = asyncio.run(go())
    assert [o.window_id for o in world.kept] == [4411, 4412, 4411, 4412]
    assert snapshot == {"following": [GHOST_ID], "counts": {"observed": 4, "kept": 4}}
    assert {after for _, window, after in observer.asked[2:4]} == {(1, 7)}    # each window: after its last frame
    first = observer.asked[0][1]
    assert (first.pid, first.window_id, first.bundle_id, first.frame, first.covered) == (
        812, 4411, "com.apple.terminal", (1440, 0, 400, 300), False)


def test_a_covered_window_is_kept_as_its_refusal(world):
    world.windows = [_window(1, (1440, 0, 400, 300)), _window(2, (1500, 0, 400, 300))]

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return service.counts
    counts = asyncio.run(go())
    assert counts == {"observed": 2, "refused:window_covered": 2, "kept": 2}
    assert {o.verdict.reason for o in world.kept} == {fg.Reason.WINDOW_COVERED}


def test_a_stream_that_ends_is_let_go_and_a_new_one_followed(world):
    observer = Observer()
    world.windows = [_window(4411, (1440, 0, 400, 300))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        _end_stream(world)
        await _until(lambda: not service.snapshot()["following"])
        _start_stream(world)
        await _until(lambda: len(world.kept) == 2)                  # the new stream's first frame, at once
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())


def test_one_windows_failed_read_is_counted_and_the_others_go_on(world):
    observer = Observer()
    observer.fail_for = {1}
    world.windows = [_window(1, (1440, 0, 100, 100)), _window(2, (2000, 0, 100, 100))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return service.counts
    counts = asyncio.run(go())
    assert counts == {"failed": 1, "observed": 1, "kept": 1} and world.kept[0].window_id == 2


def test_a_record_that_could_not_be_written_is_counted(world):
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def refuse(observation):
        return False
    world.keep = refuse

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: service.counts.get("unwritten"))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return service.counts
    assert asyncio.run(go()) == {"observed": 1, "unwritten": 1}


def test_a_window_gone_is_forgotten_so_its_return_is_read_again(world):
    observer = Observer()
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        world.windows = []
        ring_commits.woke(ring_name(GHOST_ID))
        await _until(lambda: world.truth_asked == 2)
        world.windows = [_window(1, (1440, 0, 100, 100))]
        ring_commits.woke(ring_name(GHOST_ID))
        await _until(lambda: len(observer.asked) == 2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert observer.asked[-1][2] is None                            # not "after" what was seen before it left


def test_under_memory_strain_nothing_is_read_until_the_authority_says_pressure_changed(world, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.observation_service")
    observer = Observer()
    world.windows = [_window(1, (1440, 0, 100, 100))]
    world.strained = "memory pressure is critical"

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: service.counts.get("strained") == 1)
        ring_commits.woke(ring_name(GHOST_ID))                     # still strained: still not read
        await _until(lambda: service.counts.get("strained") == 2)
        assert observer.asked == [] and world.truth_asked == 0
        world.strained = ""
        await service._pressure_told("normal", None)               # the authority's word, no new frame
        await _until(lambda: len(world.kept) == 1)
        said = [r.getMessage() for r in caplog.records]
        assert sum("not observing: memory pressure is critical" in m for m in said) == 1   # said once, not per wake
        assert any("observing again" in m for m in said)
        world.strained = "memory pressure is critical"             # a second episode is said again
        ring_commits.woke(ring_name(GHOST_ID))
        await _until(lambda: service.counts.get("strained") == 3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    said = [r.getMessage() for r in caplog.records]
    assert sum("not observing: memory pressure is critical" in m for m in said) == 2


def test_with_no_memory_authority_running_background_observation_does_not_run(monkeypatch):
    from backend.core import memory_budget_broker
    monkeypatch.setattr(memory_budget_broker, "get_memory_budget_broker", lambda: None)
    assert asyncio.run(svc._strained()) == "no memory authority is running"


def test_the_authoritys_own_answer_is_asked_at_background_priority(monkeypatch):
    from backend.core import memory_budget_broker
    from backend.core.memory_types import BudgetPriority
    asked = []

    class Broker:
        async def strained(self, priority):
            asked.append(priority)
            return ""
    monkeypatch.setattr(memory_budget_broker, "get_memory_budget_broker", lambda: Broker())
    assert asyncio.run(svc._strained()) == "" and asked == [BudgetPriority.BACKGROUND]


def test_the_service_registers_with_the_authority_and_leaves_when_it_ends(world, monkeypatch):
    from backend.core import memory_budget_broker
    registered = []

    class Broker:
        def register_pressure_observer(self, callback):
            registered.append(("in", callback))

        def unregister_pressure_observer(self, callback):
            registered.append(("out", callback))
    monkeypatch.setattr(memory_budget_broker, "get_memory_budget_broker", lambda: Broker())

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return service
    service = asyncio.run(go())
    assert [r[0] for r in registered] == ["in", "out"] and registered[0][1] == service._pressure_told


def test_switched_off_no_stream_is_followed_and_a_follower_ends_at_its_next_wake(world, monkeypatch):
    switch = {"on": True}
    monkeypatch.setattr(svc, "service_settings",
                        lambda: svc.ServiceSettings(switch["on"], 1.0))
    observer = Observer()
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        switch["on"] = False
        observer.mark = (1, 8)
        ring_commits.woke(ring_name(GHOST_ID))
        await _until(lambda: service._followers[GHOST_ID].done())
        ghost_sight._CHANGED.tell()
        await _until(lambda: not service.snapshot()["following"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert len(world.kept) == 1                                     # the new frame was not read once switched off


def test_a_stream_that_does_not_tell_its_commits_here_is_not_followed(world, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.observation_service")
    observer = Observer()

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        world.running = (GHOST_ID,)                                 # registered, but no ring tap in this process
        ghost_sight._CHANGED.tell()
        await _until(lambda: GHOST_ID in service._followers and service._followers[GHOST_ID].done())
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert observer.asked == [] and any("does not tell its commits" in r.getMessage() for r in caplog.records)


def test_stopping_the_service_stops_every_follower(world):
    observer = Observer()
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def go():
        service = _service(world, observer)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        follower = service._followers[GHOST_ID]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return follower.done() and follower.cancelled(), service    # finished BEFORE the service returned
    finished, service = asyncio.run(go())
    assert finished and service.snapshot()["following"] == []


def test_a_follower_that_failed_is_said_and_replaced_at_the_next_step(world, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.WARNING, logger="backend.vision.observation_service")
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def broken_truth(timeout_s):
        raise RuntimeError("window server gone")

    async def go():
        service = _service(world)
        service._truth = broken_truth
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: GHOST_ID in service._followers and service._followers[GHOST_ID].done())
        service._truth = world.truth
        ghost_sight._CHANGED.tell()
        await _until(lambda: len(world.kept) == 1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert any("following display 21 ended" in r.getMessage() for r in caplog.records)


def test_the_process_has_one_service_and_its_entry_point_runs_it(monkeypatch):
    svc.reset_for_tests()
    ran = []

    async def run(self):
        ran.append(self)
    monkeypatch.setattr(svc.ObservationService, "run", run)
    asyncio.run(svc.run())
    assert ran == [svc.get_service()] and svc.get_service() is svc.get_service()
    svc.reset_for_tests()


def test_its_public_names_are_exactly_what_it_exports():
    assert set(svc.__all__) == {"ObservationService", "ServiceSettings", "get_service", "reset_for_tests", "run",
                                "service_settings", "windows_on"}
    assert set(ledger.__all__) == {"SCHEMA", "bounds", "entry_of", "keep", "keep_now", "ledger_path", "reasons",
                                   "records", "reset_for_tests", "text_of"}
    assert all(hasattr(svc, n) for n in svc.__all__) and all(hasattr(ledger, n) for n in ledger.__all__)


# ------------------------------------------------------------------ the kernel starts it once, kernel-owned
def test_the_kernel_starts_the_service_once_the_boot_settles_as_a_tracked_task():
    source = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text(encoding="utf-8")
    start = source.index("def _start_observation_service(")
    body = source[start:source.index("_event_bus.subscribe(_start_observation_service)")]
    assert "SupervisorEventType.STARTUP_COMPLETE" in body
    assert "create_safe_task(observation_service.run()" in body
    assert "self._track_background_task(task" in body and "_observation_service_started" in body


# ------------------------------------------------------------------ gaps the first mutation run left
def _with_ledger(monkeypatch, declared):
    real = policy_file.section

    def section(name):
        found = dict(real(name))
        if name == "vision_egress":
            observation = dict(found["observation"])
            observation.pop("ledger", None)
            if declared is not None:
                observation["ledger"] = declared
            found["observation"] = observation
        return found
    monkeypatch.setattr(policy_file, "section", section)


def test_the_smallest_bounds_are_still_bounds(kept_ledger, monkeypatch):
    _with_ledger(monkeypatch, {"max_records": 1, "max_age_s": 1})
    assert ledger.bounds() == {"max_records": 1, "max_age_s": 1.0}


@pytest.mark.parametrize("declared, why", [
    (None, "vision_egress.observation.ledger is not in the policy"),
    ({"max_records": 2.5, "max_age_s": 1}, "max_records is not a whole number"),
    ({"max_records": 2, "max_age_s": 0}, "max_age_s is not a positive number"),
])
def test_a_refused_ledger_declaration_says_exactly_why(kept_ledger, monkeypatch, caplog, declared, why):
    _with_ledger(monkeypatch, declared)
    assert ledger.bounds() is None
    assert any(why in r.getMessage() for r in caplog.records)


def test_an_entry_names_files_in_the_default_folder_when_none_is_given(kept_ledger):
    root = kept_ledger / "vision" / "observations"
    entry = ledger.entry_of(_observation(frame=str(root / "a.png"), said=str(root / "a.txt")))
    assert (entry["frame_file"], entry["text_file"]) == ("a.png", "a.txt")


def test_the_policys_notice_is_said_again_once_it_held_and_then_broke(monkeypatch, caplog):
    svc.reset_for_tests()
    real = policy_file.section
    broken = {"now": True}

    def section(name):
        found = dict(real(name))
        if name == "vision_egress" and broken["now"]:
            observation = dict(found["observation"])
            observation.pop("service", None)
            found["observation"] = observation
        return found
    monkeypatch.setattr(policy_file, "section", section)
    svc.service_settings()
    broken["now"] = False
    assert svc.service_settings() is not None
    broken["now"] = True
    svc.service_settings()
    assert sum("nothing is observed" in r.getMessage() for r in caplog.records) == 2


def test_its_settings_cannot_be_changed_once_read():
    import dataclasses
    with pytest.raises(dataclasses.FrozenInstanceError):
        svc.ServiceSettings(True, 1.0).enabled = False


def test_the_apps_bundle_and_the_window_server_are_asked_of_the_system(monkeypatch):
    from backend.core import desktop_truth
    from backend.ghost_hands import running_apps
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: f"com.app.{pid}")
    assert svc._bundle_of(7) == "com.app.7"

    def broken(pid):
        raise RuntimeError("no such process")
    monkeypatch.setattr(running_apps, "bundle_of", broken)
    assert svc._bundle_of(7) == ""
    asked = []

    async def bounded(timeout=None):
        asked.append(timeout)
        return "truth"
    monkeypatch.setattr(desktop_truth, "bounded_truth", bounded)
    assert asyncio.run(svc._truth(1.5)) == "truth" and asked == [1.5]


def test_by_default_it_observes_with_the_gated_observer_and_keeps_in_the_ledger():
    from backend.vision.ghost_observation import Observer as RealObserver
    service = svc.ObservationService()
    assert isinstance(service._observer, RealObserver) and service._keep is ledger.keep


def test_a_reset_gives_the_process_a_new_service():
    svc.reset_for_tests()
    first = svc.get_service()
    svc.reset_for_tests()
    assert svc.get_service() is not first
    svc.reset_for_tests()


def test_without_its_policy_the_service_follows_nothing_and_keeps_running(world, monkeypatch):
    monkeypatch.setattr(svc, "service_settings", lambda: None)

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await asyncio.sleep(0.02)
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return alive, service.snapshot()["following"]
    assert asyncio.run(go()) == (True, [])


def test_a_follower_cancelled_from_outside_is_let_go_without_harm(world):
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        service._followers[GHOST_ID].cancel()
        await asyncio.sleep(0)
        ghost_sight._CHANGED.tell()
        await _until(lambda: GHOST_ID in service._followers and not service._followers[GHOST_ID].done())
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return alive
    assert asyncio.run(go()) is True


def test_a_display_no_longer_streaming_is_let_go_even_before_its_ring_says_so(world):
    world.windows = [_window(1, (1440, 0, 100, 100))]

    async def go():
        service = _service(world)
        task = asyncio.ensure_future(service.run())
        await asyncio.sleep(0)
        _start_stream(world)
        await _until(lambda: len(world.kept) == 1)
        follower = service._followers[GHOST_ID]
        world.running = ()                                          # dropped from the registry; ring not ended
        ghost_sight._CHANGED.tell()
        await _until(lambda: follower.done())
        cancelled = follower.cancelled()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return cancelled
    assert asyncio.run(go()) is True
