"""core/stall_ledger.py + the stall sampler's record + body_sense's ``stalled`` kind.

Senses -> O+V, Item 3 (BodySense stall feeds): the loop sentinel measured that
the loop was gone and the stall sampler dumped every stack while it was gone,
to a log only a person read (2026-11-30: 23 dumps, ranked by hand, to find
``frame_pipeline._dhash`` on the loop). The sampler now keeps one structural
record per stall -- where the loop thread was, how long it had been gone --
and the body's sense proposes against a place that keeps blocking the loop
across separate runs.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
import time
from typing import Any, Dict, List

import pytest

from backend.core import hands_ledger, policy_file
from backend.core import stall_ledger as sl
from backend.core import turn_trace as tt
from backend.core.ouroboros.governance.intake.sensors import body_sense as bs
from backend.hud import loop_sentinel, stall_sampler

BODY = {"enabled": True, "poll_interval_s": 60, "min_sessions": 2, "min_recurrence": 2, "max_proposals": 2,
        "slow_factor": 3.0, "slow_excess_s": 1.0, "baseline_min_samples": 4}
PLACE = "backend/vision/realtime/frame_pipeline.py in _dhash"
HERE = "tests/governance/test_loop_stall_sense.py"


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    held = {"body_sense": dict(BODY), "senses": {"mode": "propose"},
            "stall_ledger": {"max_records": 50, "max_age_s": 86400}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held[n]))
                        if n in held else real(n, *a, **k))
    sl.reset_for_tests()
    yield held
    sl.reset_for_tests()


def stall(session: str, lag: float = 1.5, place: Any = PLACE, cause: str = "loop",
          program: Any = None) -> Dict[str, Any]:
    return {"at": 1000.0, "session": session, "lag_s": lag, "stalled_in": place, "cause": cause, "program": program}


# ------------------------------------------------------------------ one place format, shared
def test_one_place_format_and_shape_for_every_record_that_names_code():
    assert tt.place(tt.__file__, "opened_in") == "backend/core/turn_trace.py in opened_in"
    assert tt.PLACE.match(PLACE) and not tt.PLACE.match("open my private note")
    assert hands_ledger._PLACE is tt.PLACE                           # the hands keep the same shape
    assert tt.in_repository(tt.__file__) and not tt.in_repository(json.__file__)
    assert tt.in_repository(None) is False                           # type: ignore[arg-type]


# ------------------------------------------------------------------ where the loop thread is
def _blocked_here(release: threading.Event, ready: threading.Event) -> None:
    ready.set()
    release.wait(5)                                                   # innermost frame: threading.py


def test_the_place_is_the_innermost_frame_of_this_repository_on_that_thread():
    release, ready = threading.Event(), threading.Event()
    worker = threading.Thread(target=_blocked_here, args=(release, ready))
    worker.start()
    try:
        ready.wait(2)
        time.sleep(0.05)
        assert sl.loop_place(worker.ident) == f"{HERE} in _blocked_here"     # the stdlib wait is charged to it
    finally:
        release.set()
        worker.join()


def test_a_thread_in_no_code_of_the_repository_has_no_place():
    release = threading.Event()
    worker = threading.Thread(target=release.wait, args=(5,))       # only threading.py on its stack
    worker.start()
    try:
        time.sleep(0.05)
        assert sl.loop_place(worker.ident) is None
    finally:
        release.set()
        worker.join()


@pytest.mark.parametrize("thread_id", [None, True, "1", 1.5, -1, 0, [1]])
def test_no_thread_or_an_unknown_one_has_no_place(thread_id):
    assert sl.loop_place(thread_id) is None


def test_the_watchers_own_code_is_never_the_place():
    assert sl._watcher(loop_sentinel.__file__) and sl._watcher(stall_sampler.__file__) and sl._watcher(sl.__file__)
    assert not sl._watcher(tt.__file__)

    def watcher_frame():
        return sys._getframe()
    frame = watcher_frame()
    real = sl._watcher
    try:
        sl._watcher = lambda path: path == frame.f_code.co_filename and frame.f_code.co_name  # noqa: E731
        assert sl.where(frame) != f"{HERE} in watcher_frame"
    finally:
        sl._watcher = real


def test_a_lambda_is_charged_to_the_named_code_that_holds_it():
    def holder():
        return (lambda: sl.where(sys._getframe()))()
    assert holder() == f"{HERE} in holder"


def test_a_place_not_of_the_shape_is_none(monkeypatch):
    def inner():
        return sys._getframe()
    monkeypatch.setattr(sl, "place", lambda path, function: "open my private note")
    assert sl.where(inner()) is None
    assert sl.where(None) is None


# ------------------------------------------------------------------ the record
def test_a_record_holds_exactly_its_fields_and_nothing_else():
    entry = sl.entry_of(lag_s=1.23456, stalled_in=PLACE, at=5.0)
    assert set(entry) == set(sl.fields()) and entry["lag_s"] == 1.235 and entry["at"] == 5.0
    assert sl.structural(entry)


@pytest.mark.parametrize("lag", [0, -1, float("inf"), float("nan"), True, "2", None])
def test_a_stall_of_no_length_is_not_kept(lag):
    assert sl.entry_of(lag_s=lag, stalled_in=PLACE) is None


@pytest.mark.parametrize("place", ["open my private note", 7, "x.py in", ""])
def test_a_place_not_of_the_shape_is_kept_as_none(place):
    assert sl.entry_of(lag_s=1.0, stalled_in=place)["stalled_in"] is None


@pytest.mark.parametrize("change", [
    {"extra": 1}, {"lag_s": 0}, {"lag_s": True}, {"lag_s": "1"}, {"stalled_in": "words said"},
    {"session": "NOT-HEX"}, {"session": 7}, {"cause": "other"}, {"program": "osascript"},
    {"cause": "spawn", "program": "osascript -e 'tell application'"},
])
def test_a_record_this_module_could_not_have_written_is_not_structural(change):
    assert not sl.structural({**stall("ab12"), **change})
    assert not sl.structural("a string") and not sl.structural({"at": 1})


def test_a_stall_is_kept_owner_only_and_read_back():
    assert sl.keep_now(lag_s=2.5, stalled_in=PLACE, at=time.time())
    (record,) = sl.records()
    assert record["stalled_in"] == PLACE and record["lag_s"] == 2.5
    assert stat.S_IMODE(os.stat(sl.ledger_path()).st_mode) == 0o600


def test_the_ledger_is_the_users_own_state_beside_the_hands_ledger():
    assert sl.ledger_path().parent.parent == hands_ledger.ledger_path().parent.parent
    assert sl.ledger_path().parent.name == "body" and sl.ledger_path().name == sl.NAME


def test_no_bounds_declared_keeps_nothing_and_says_so_once(_policy, caplog):
    _policy["stall_ledger"] = None
    assert sl.bounds() is None and sl.keep_now(lag_s=1.0, stalled_in=PLACE) is False
    sl.bounds()
    assert sum("stall_ledger does not hold" in r.getMessage() for r in caplog.records) == 1


def test_a_failing_ledger_never_raises(monkeypatch):
    monkeypatch.setattr(sl, "entry_of", lambda **k: (_ for _ in ()).throw(RuntimeError("boom")))
    assert sl.keep_now(lag_s=1.0) is False


# ------------------------------------------------------------------ the sentinel and the sampler
def test_the_sentinel_publishes_the_thread_its_loop_runs_on(monkeypatch):
    monkeypatch.setenv("JARVIS_LOOP_SENTINEL_ENABLED", "true")
    sentinel = loop_sentinel.LoopSentinel()
    assert sentinel._loop_thread is None

    async def go():
        sentinel.start()
        await asyncio.sleep(0.05)
        seen = sentinel._loop_thread
        await sentinel.stop()
        return seen
    assert asyncio.run(go()) == threading.get_ident()


def test_the_sampler_keeps_where_the_loop_thread_is_before_it_dumps(monkeypatch):
    release, ready = threading.Event(), threading.Event()
    worker = threading.Thread(target=_blocked_here, args=(release, ready))
    worker.start()
    order: List[str] = []
    kept: List[Dict[str, Any]] = []

    class Sentinel:
        _loop_thread = None
    fake = Sentinel()
    monkeypatch.setattr(loop_sentinel, "_SENTINEL", fake)
    monkeypatch.setattr(sl, "keep_now", lambda **stall: order.append("kept") or kept.append(stall) or True)
    from backend.core.ouroboros.battle_test import oob_diagnostics
    monkeypatch.setattr(oob_diagnostics, "dump_all_threads", lambda file=None: order.append("dumped") or True)
    monkeypatch.setattr(stall_sampler, "_dump_path", lambda: None)
    try:
        ready.wait(2)
        time.sleep(0.05)
        fake._loop_thread = worker.ident
        stall_sampler.StallSampler()._capture(1.75)
    finally:
        release.set()
        worker.join()
    assert order[0] == "kept" and "dumped" in order
    assert kept == [{"lag_s": 1.75, "stalled_in": f"{HERE} in _blocked_here"}]


def test_with_no_sentinel_the_stall_is_kept_without_a_place(monkeypatch):
    kept: List[Dict[str, Any]] = []
    monkeypatch.setattr(loop_sentinel, "_SENTINEL", None)
    monkeypatch.setattr(sl, "keep_now", lambda **stall: kept.append(stall) or True)
    stall_sampler.StallSampler()._keep_stall(0.9)
    assert kept == [{"lag_s": 0.9, "stalled_in": None}]


def test_a_failing_stall_ledger_never_stops_the_dump(monkeypatch):
    dumped: List[bool] = []
    monkeypatch.setattr(sl, "keep_now", lambda **stall: (_ for _ in ()).throw(OSError("disk full")))
    from backend.core.ouroboros.battle_test import oob_diagnostics
    monkeypatch.setattr(oob_diagnostics, "dump_all_threads", lambda file=None: dumped.append(True) or True)
    monkeypatch.setattr(stall_sampler, "_dump_path", lambda: None)
    stall_sampler.StallSampler()._capture(1.0)
    assert dumped == [True]


# ------------------------------------------------------------------ the body's sense
def test_a_place_that_blocks_the_loop_across_runs_is_one_finding_in_seconds():
    records = [stall("a1", 1.5), stall("a1", 0.5), stall("b2", 2.0)]
    (cluster,) = bs.clusters(records, BODY)
    assert cluster.key == (bs.STALLED, PLACE, sl.LOOP, "") and cluster.weight == pytest.approx(4.0)
    assert cluster.place == PLACE and cluster.recurrence == 3 and len(cluster.sessions) == 2


def test_one_run_or_an_unknown_place_or_a_record_it_could_not_have_written_counts_for_nothing():
    assert bs.clusters([stall("a1"), stall("a1"), stall("a1")], BODY) == []            # one run
    assert bs.clusters([stall("a1", place=None), stall("b2", place=None)], BODY) == []  # no code owns it
    forged = {**stall("b2"), "said": "open my private note"}
    assert bs.clusters([stall("a1"), forged], BODY) == []


def test_stalls_and_turns_are_read_together_and_each_kind_stays_its_own():
    turn = {"session": "a1", "spans": [{"name": "brain", "ms": 10.0, "status": "error", "id": "brain", "parent": ""}],
            "unattributed": [], "late": []}
    records = [turn, {**turn, "session": "b2"}, stall("a1"), stall("b2")]
    kinds = sorted(c.key[0] for c in bs.clusters(records, BODY))
    assert kinds == [bs.FAILED, bs.STALLED]


def test_the_sense_reads_the_stall_ledger_and_wakes_when_it_changes(monkeypatch):
    monkeypatch.setattr(tt, "records", lambda **_: [{"session": "t"}])
    monkeypatch.setattr(sl, "records", lambda: [stall("a1")])
    sense = bs.BodySense()
    assert sense.read() == [{"session": "t"}, stall("a1")]
    assert sl.ledger_path() in sense.watch() and tt.trace_path() in sense.watch()


def test_the_proposal_names_the_place_and_says_stalls(monkeypatch, tmp_path):
    target = tmp_path / "backend" / "vision" / "realtime" / "frame_pipeline.py"
    target.parent.mkdir(parents=True)
    target.write_text("def _dhash(): pass\n")
    monkeypatch.setattr(bs, "_REPO", tmp_path)
    (cluster,) = bs.clusters([stall("a1", 1.5), stall("b2", 2.0)], BODY)
    proposal = bs.BodySense().proposal(cluster, BODY)
    assert proposal.target_file == "backend/vision/realtime/frame_pipeline.py"
    assert "_dhash" in proposal.description and "off the loop" in proposal.description
    assert "over 2 stalls in 2 separate runs" in proposal.rationale
    assert proposal.evidence["kind"] == bs.STALLED and proposal.evidence["place"] == PLACE
    assert bs.described(cluster).startswith("body: the event loop blocked, 3.5 s in all: 2 times in 2 runs")


def test_a_turn_still_says_turns():
    turn = {"session": "a1", "spans": [{"name": "brain", "ms": 10.0, "status": "error", "id": "brain", "parent": "",
                                         "opened_in": "backend/core/x.py in f"}], "unattributed": [], "late": []}
    (cluster,) = bs.clusters([turn, {**turn, "session": "b2"}], BODY)
    assert "turns in 2 separate runs" in bs.BodySense().proposal(cluster, BODY).rationale \
        if bs.target(cluster)[0] else True


def test_the_shipped_policy_declares_the_stall_ledger(monkeypatch):
    monkeypatch.undo()
    sl.reset_for_tests()
    assert sl.bounds() == {"max_records": 400, "max_age_s": 1209600}


# ------------------------------------------------------------------ the spawn seam's feed
SPAWNED = "backend/core/desktop_open.py in open_app"


@pytest.mark.parametrize("cause,program,kept", [
    ("spawn", "osascript", "osascript"),
    ("spawn", "/usr/bin/osascript -e secret", None),     # never its arguments
    ("loop", "osascript", None),                          # a program only for a spawn
])
def test_a_spawn_keeps_its_programs_file_name_and_nothing_else(cause, program, kept):
    entry = sl.entry_of(lag_s=1.0, stalled_in=SPAWNED, cause=cause, program=program)
    assert entry["cause"] == cause and entry["program"] == kept and sl.structural(entry)


def test_a_cause_not_of_the_vocabulary_is_not_kept():
    assert sl.entry_of(lag_s=1.0, cause="other") is None and sl.entry_of(lag_s=1.0, cause=None) is None


def _asked_for_a_child():
    return sl.called_from()


def _asks():
    return _asked_for_a_child()


def test_the_code_that_asked_is_the_callers_caller():
    assert _asks() == f"{HERE} in _asks"


def test_the_seam_names_the_code_that_asked_sync_and_async(monkeypatch):
    from backend.core import spawn_seam
    told: List[Any] = []
    real = spawn_seam.spawn

    def sync_caller():
        spawn_seam.spawn(["/usr/bin/true"], on_done=told.append).wait()

    async def async_caller():
        child = await asyncio.create_subprocess_exec("/usr/bin/true")
        await child.wait()
    sync_caller()
    assert told[-1].called_from == f"{HERE} in sync_caller"
    monkeypatch.setattr(spawn_seam, "spawn", lambda *a, **k: real(*a, **{**k, "on_done": told.append}))
    loop = spawn_seam.KernelEventLoop()
    try:
        loop.run_until_complete(async_caller())
    finally:
        loop.close()
    assert told[-1].called_from == f"{HERE} in async_caller"
    assert spawn_seam._CALLED_FROM.get() is None                      # never left set
    assert "from=" in told[-1].describe()


def test_a_spawn_past_the_stall_bound_is_kept_and_one_within_it_is_not(monkeypatch):
    from backend.core import spawn_seam
    kept: List[Dict[str, Any]] = []
    monkeypatch.setattr(sl, "keep_off_loop", lambda **stall: kept.append(stall))
    monkeypatch.setattr(spawn_seam, "stall_bound_s", lambda: 0.5)
    monkeypatch.setattr(spawn_seam, "_host_waking", lambda: None)

    class Probe:
        def __init__(self, worst):
            self.worst = worst

        def worst_ms(self):
            return self.worst

        def seal(self, finish):
            finish()
    rec = spawn_seam.SpawnRecord(spawner="thread", program="osascript", thread="w", on_loop_thread=False,
                                 called_from=SPAWNED)
    spawn_seam._told(rec, Probe(900.0), None)
    assert kept == [{"lag_s": 0.9, "stalled_in": SPAWNED, "cause": sl.SPAWN, "program": "osascript"}]
    kept.clear()
    spawn_seam._told(rec, Probe(100.0), None)                          # within the bound
    assert kept == []
    monkeypatch.setattr(spawn_seam, "_host_waking", lambda: type("W", (), {"said": lambda self: "waking"})())
    spawn_seam._told(rec, Probe(900.0), None)                          # the Mac was waking: not this spawn's
    assert kept == []


def test_a_synchronous_spawn_on_the_loop_thread_is_weighed_by_its_own_time(monkeypatch):
    from backend.core import spawn_seam
    kept: List[Dict[str, Any]] = []
    monkeypatch.setattr(sl, "keep_off_loop", lambda **stall: kept.append(stall))
    rec = spawn_seam.SpawnRecord(spawner="thread", program="git", thread="MainThread", on_loop_thread=True,
                                 wall_ms=1200.0)
    spawn_seam._keep(rec)
    assert kept == [{"lag_s": 1.2, "stalled_in": None, "cause": sl.SPAWN, "program": "git"}]


def test_no_ledger_or_a_failing_one_never_fails_a_spawn(monkeypatch):
    from backend.core import spawn_seam
    rec = spawn_seam.SpawnRecord(spawner="thread", program="git", thread="w", on_loop_thread=False)
    monkeypatch.setattr(sl, "keep_off_loop", lambda **stall: (_ for _ in ()).throw(OSError("full")))
    spawn_seam._keep(rec)
    monkeypatch.setattr(spawn_seam, "_stall_ledger", None)
    spawn_seam._keep(rec)
    assert spawn_seam._caller() == ""


def test_kept_off_the_loop_when_one_runs_and_here_when_none_does(monkeypatch):
    threads: List[str] = []
    monkeypatch.setattr(sl, "keep_now", lambda **stall: threads.append(threading.current_thread().name) or True)
    sl.keep_off_loop(lag_s=1.0)
    assert threads == [threading.current_thread().name]

    async def go():
        sl.keep_off_loop(lag_s=1.0)
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert threads[-1] != "MainThread"


def test_a_spawn_and_a_loop_stall_at_one_place_are_two_findings_each_said_as_itself(monkeypatch, tmp_path):
    records = [stall("a1", 1.0, SPAWNED, "spawn", "osascript"), stall("b2", 1.0, SPAWNED, "spawn", "osascript"),
               stall("a1", 2.0, SPAWNED), stall("b2", 2.0, SPAWNED)]
    found = {c.key: c for c in bs.clusters(records, BODY)}
    spawned = found[(bs.STALLED, SPAWNED, sl.SPAWN, "osascript")]
    blocked = found[(bs.STALLED, SPAWNED, sl.LOOP, "")]
    assert bs.describe(spawned).startswith("body: starting osascript kept the event loop waiting, 2.0 s in all")
    assert bs.describe(blocked).startswith("body: the event loop blocked, 4.0 s in all")
    target = tmp_path / "backend" / "core" / "desktop_open.py"
    target.parent.mkdir(parents=True)
    target.write_text("def open_app(): pass\n")
    monkeypatch.setattr(bs, "_REPO", tmp_path)
    asked = bs.BodySense().proposal(spawned, BODY).description
    assert asked.startswith("Starting the child process osascript from open_app (backend/core/desktop_open.py)")
    assert bs.BodySense().proposal(blocked, BODY).description.startswith("The event loop is blocked in open_app")


def test_a_stall_kept_later_carries_the_time_it_happened(monkeypatch):
    stamped: List[Dict[str, Any]] = []
    monkeypatch.setattr(sl, "keep_now", lambda **stall: stamped.append(stall) or True)
    before = time.time()

    async def go():
        sl.keep_off_loop(lag_s=1.0)
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert before <= stamped[0]["at"] <= time.time()


def _later_sync_spawn(spawn_seam, told):
    spawn_seam.spawn(["/usr/bin/true"], on_done=told.append).wait()


def test_after_an_asyncio_spawn_a_later_one_in_the_same_task_names_its_own_caller(monkeypatch):
    """The asking code is set for the one spawn it was captured for, then
    taken back: never left for the next spawn in the same task to inherit."""
    from backend.core import spawn_seam
    told: List[Any] = []
    real = spawn_seam.spawn
    monkeypatch.setattr(spawn_seam, "spawn", lambda *a, **k: real(*a, **{**k, "on_done": told.append}))

    async def both():
        child = await asyncio.create_subprocess_exec("/usr/bin/true")
        await child.wait()
        _later_sync_spawn(spawn_seam, told)
    loop = spawn_seam.KernelEventLoop()
    try:
        loop.run_until_complete(both())
    finally:
        loop.close()
    assert told[0].called_from == f"{HERE} in both"
    assert told[-1].called_from == f"{HERE} in _later_sync_spawn"
