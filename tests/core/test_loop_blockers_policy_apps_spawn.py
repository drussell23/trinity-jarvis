"""The three event-loop blockers of the 2026-11-25 13:16 boot, each at its cause.

1. ``voice_brain_lane.job_spec`` parsed the whole policy file on every call (2.04 s
   and 0.53 s wedged): every reader now asks ``policy_file``, parsed once per change,
   pre-warmed off the loop at the kernel's start, re-parsed off the loop on change.
2. ``UnifiedCommandProcessor.__init__`` -> ``DynamicAppController.__init__`` read
   every installed app's Info.plist on the loop (0.63 s): scanned once, off the loop,
   learned in the background.
3. ``lean_loop._ensure_frame_server`` used ``asyncio.create_subprocess_exec``, whose
   Popen forks ON the loop thread (0.51 s): ``async_offload.spawn_off_loop``. The
   frame server itself is gone since (Ferrari PR2-3): the loop's capture starts the
   in-process stream through its one owner instead
   (tests/core/test_frame_server_retired.py).

No test plays audio, opens an app or reaches the operator's desktop: the app
catalog, the opener and the running apps are stand-ins.
"""
from __future__ import annotations

import ast
import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import policy_file

REPO = Path(__file__).resolve().parents[2]
POLICY = REPO / "backend/core/ouroboros/governance/brain_selection_policy.yaml"


@pytest.fixture
def policy_copy(tmp_path, monkeypatch):
    """The shipped policy, copied where a test may change it, located there
    (``policy_file.location``: the one locator, which O+V's asks too)."""
    copy = tmp_path / "brain_selection_policy.yaml"
    copy.write_text(POLICY.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(policy_file, "location", lambda: copy)
    policy_file.reset_for_tests()
    yield copy
    policy_file.reset_for_tests()


@pytest.fixture
def parses(monkeypatch):
    """Every parse of a YAML document, by the thread that made it: the policy
    reader's own (``parse_strict``) and any reader's ``yaml.safe_load``."""
    import yaml

    made: List[str] = []

    def counting(real):
        def counted(*args, **kwargs):
            made.append(threading.current_thread().name)
            return real(*args, **kwargs)
        return counted
    monkeypatch.setattr(yaml, "safe_load", counting(yaml.safe_load))
    monkeypatch.setattr(policy_file, "parse_strict", counting(policy_file.parse_strict))
    return made


# -- 1. the policy file: parsed once per change, off the loop -------------------------------------

def test_no_module_parses_the_policy_file_but_the_one_reader_and_its_locator():
    """Every reader of brain_selection_policy.yaml asks policy_file, the one
    locator (``policy_file.location``); O+V's provider_topology asks it too.
    Found by asking who locates the file."""
    found = set()
    for path in (REPO / "backend").rglob("*.py"):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "_locate_policy_yaml()" in text:
            found.add(str(path.relative_to(REPO)))
    assert found == {"backend/core/ouroboros/governance/provider_topology.py"}
    source = (REPO / "backend/core/ouroboros/governance/provider_topology.py").read_text(encoding="utf-8")
    assert "policy_file.location()" in source


def test_the_readers_share_one_parse(policy_copy, parses, monkeypatch):
    from backend.core import paid_prices, task_budget, tainted_fields, voice_brain_lane
    from backend.vision import capture_mask, causal_ledger, loop_state

    job = next(iter(policy_file.section("assistant_models")["jobs"]))
    monkeypatch.setattr(paid_prices, "_table", None)                   # its table derived again: from the one parse
    for _ in range(3):
        voice_brain_lane.job_spec(job)
        task_budget.limits()
        tainted_fields.unlocated_ttl_s()
        capture_mask.padding_points()
        causal_ledger.effects_policy()
        loop_state.policy()
        paid_prices._load()
    assert len(parses) == 1, parses                                   # one parse for every reader, every call


def test_a_lookup_takes_under_a_millisecond_once_parsed(policy_copy):
    policy_file.section("assistant_models")
    t0 = time.perf_counter()
    for _ in range(200):
        policy_file.section("assistant_models")
    assert (time.perf_counter() - t0) / 200 < 0.001


def test_an_edit_is_seen_and_parsed_once(policy_copy, parses):
    before = policy_file.section("vision_loop")["capture_mask"]["padding_pt"]
    text = policy_copy.read_text(encoding="utf-8").replace(f"padding_pt: {before}", f"padding_pt: {before + 7}", 1)
    policy_copy.write_text(text, encoding="utf-8")
    os.utime(policy_copy, ns=(time.time_ns(), time.time_ns() + 1_000_000))   # a later mtime, whatever the clock
    assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == before + 7
    policy_file.section("vision_loop")
    assert len(parses) == 2


def test_the_kernel_prewarms_on_a_worker_thread_and_follows_edits_off_the_loop(policy_copy, parses):
    from backend.core import file_watch
    if not file_watch.available():
        pytest.skip("no kqueue on this host")

    async def go():
        loop_thread = threading.current_thread().name
        assert await policy_file.prewarm() is True
        assert parses and parses[-1] != loop_thread                   # the first parse: off the loop
        await asyncio.sleep(0.05)                                     # the follow armed (a test's own pause)
        text = policy_copy.read_text(encoding="utf-8")
        staged = policy_copy.with_suffix(".tmp")                       # an editor's save: written, then renamed over
        staged.write_text(text.replace("padding_pt: 4", "padding_pt: 5", 1), encoding="utf-8")
        os.replace(staged, policy_copy)
        seen = policy_copy.stat()
        on_disk = (str(policy_copy), seen.st_mtime_ns, seen.st_size)
        for _ in range(300):
            if policy_file._READ.get("stamp") == on_disk:
                break
            await asyncio.sleep(0.01)
        assert policy_file._READ.get("stamp") == on_disk               # re-parsed by the follow...
        assert len(parses) >= 2 and all(name != loop_thread for name in parses)   # ...off the loop
        count = len(parses)
        assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == 5
        assert len(parses) == count                                   # the reader found it ready
        policy_file.reset_for_tests()
    asyncio.run(go())


def test_prewarm_of_an_unreadable_policy_says_so_and_never_raises(monkeypatch, caplog):
    monkeypatch.setattr(policy_file, "location", lambda: None)
    policy_file.reset_for_tests()
    assert asyncio.run(policy_file.prewarm()) is False
    assert any("could not be read" in r.getMessage() for r in caplog.records)
    policy_file.reset_for_tests()


def test_a_reader_never_waits_on_another_threads_parse(policy_copy, monkeypatch):
    """The parse is made outside the lock: a reader asking while another thread
    parses is not held behind it."""
    started, release = threading.Event(), threading.Event()
    real = policy_file.parse_strict

    def slow(*args, **kwargs):
        if threading.current_thread().name == "slow-parser":
            started.set()
            release.wait(5)
        return real(*args, **kwargs)
    monkeypatch.setattr(policy_file, "parse_strict", slow)
    parser = threading.Thread(target=policy_file.section, args=("vision_loop",), name="slow-parser")
    parser.start()
    assert started.wait(5)
    t0 = time.monotonic()
    assert policy_file.section("vision_loop")                          # parses for itself; never blocked
    assert time.monotonic() - t0 < 2.0
    release.set()
    parser.join(5)


def test_the_kernel_prewarms_the_policy_before_anything_else():
    tree = ast.parse((REPO / "unified_supervisor.py").read_text(encoding="utf-8"))
    impl = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_startup_impl")
    first_await = next(n for n in ast.walk(impl) if isinstance(n, ast.Await))
    assert ast.unparse(first_await.value) == "_policy_file.prewarm()"


# -- 1b. while the file is followed, a reader never touches the disk ------------------------------
# 2026-11-30 19:14:54: host_power.policy (the loop sentinel's wake check) wedged
# the loop 1.27 s in location() -> Path.resolve() -> realpath, under disk
# pressure; the same frames are in 34 stall dumps of that log.

async def _until(predicate, what: str) -> None:
    for _ in range(500):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never {what}")


def _counting_location(monkeypatch, real) -> List[int]:
    looked: List[int] = []

    def counted():
        looked.append(1)
        return real
    monkeypatch.setattr(policy_file, "location", counted)
    return looked


def _replace(path: Path, text: str) -> None:
    staged = path.with_suffix(".tmp")                                  # an editor's save: written, renamed over
    staged.write_text(text, encoding="utf-8")
    os.replace(staged, path)


@pytest.fixture
def followed_kqueue():
    from backend.core import file_watch
    if not file_watch.available():
        pytest.skip("no kqueue on this host")


def test_a_followed_file_is_read_without_the_disk(policy_copy, monkeypatch, followed_kqueue):
    async def go():
        assert await policy_file.prewarm() is True
        await _until(lambda: policy_file._READ.get("followed") is not None, "followed")
        looked = _counting_location(monkeypatch, policy_copy)
        monkeypatch.setattr(Path, "stat", lambda *_a, **_k: pytest.fail("a followed read looked at the disk"))
        for _ in range(1000):
            assert policy_file.section("vision_loop")["capture_mask"]
            assert policy_file.sections()["vision_loop"]
        assert looked == []
        monkeypatch.undo()
        policy_file.reset_for_tests()
    asyncio.run(go())


def test_an_edit_to_a_followed_file_is_read_ready_and_a_bad_one_hands_the_looking_back(
        policy_copy, monkeypatch, followed_kqueue):
    import yaml

    async def go():
        assert await policy_file.prewarm() is True
        await _until(lambda: policy_file._READ.get("followed") is not None, "followed")
        good = policy_copy.read_text(encoding="utf-8")
        _replace(policy_copy, good.replace("padding_pt: 4", "padding_pt: 6", 1))
        await _until(lambda: policy_file._READ["whole"]["vision_loop"]["capture_mask"]["padding_pt"] == 6,
                     "re-parsed")
        assert policy_file._READ.get("followed") is not None
        assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == 6
        _replace(policy_copy, "vision_loop: [unclosed\n")             # a file that does not parse
        await _until(lambda: policy_file._READ.get("followed") is None, "handed back")
        with pytest.raises(yaml.YAMLError):
            policy_file.section("vision_loop")                       # its reader says so, as before
        _replace(policy_copy, good.replace("padding_pt: 4", "padding_pt: 7", 1))
        await _until(lambda: policy_file._READ.get("followed") is not None, "followed again")
        looked = _counting_location(monkeypatch, policy_copy)
        assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == 7
        assert looked == []
        policy_file.reset_for_tests()
    asyncio.run(go())


def test_a_followed_file_at_rest_costs_nothing_and_one_edit_one_look(policy_copy, monkeypatch, followed_kqueue):
    """The follow waits on the kernel: between changes it looks at nothing, and
    one save is one look (its events taken, its wake cleared)."""
    async def go():
        assert await policy_file.prewarm() is True
        await _until(lambda: policy_file._READ.get("followed") is not None, "followed")
        looks: List[int] = []
        real = policy_file._load

        def counted():
            looks.append(1)
            return real()
        monkeypatch.setattr(policy_file, "_load", counted)
        await asyncio.sleep(0.3)                                       # at rest (a test's own pause)
        assert looks == []
        _replace(policy_copy, policy_copy.read_text(encoding="utf-8").replace("padding_pt: 4", "padding_pt: 9", 1))
        await _until(lambda: policy_file._READ["whole"]["vision_loop"]["capture_mask"]["padding_pt"] == 9,
                     "re-parsed")
        await asyncio.sleep(0.3)
        assert 1 <= len(looks) <= 2, len(looks)                        # a rename may wake it twice; never a spin
        policy_file.reset_for_tests()
    asyncio.run(go())


def test_when_the_follow_ends_readers_look_at_the_disk_again(policy_copy, monkeypatch, followed_kqueue):
    async def go():
        assert await policy_file.prewarm() is True
        await _until(lambda: policy_file._READ.get("followed") is not None, "followed")
        task = policy_file._FOLLOW["task"]
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert policy_file._READ.get("followed") is None
        looked = _counting_location(monkeypatch, policy_copy)
        assert policy_file.section("vision_loop")
        assert looked == [1]
        policy_file.reset_for_tests()
    asyncio.run(go())


def test_a_follow_clears_only_its_own_mark():
    policy_file.reset_for_tests()
    older, newer = object(), object()
    policy_file._mark_followed(newer, True)
    policy_file._mark_followed(older, False)                         # a cancelled follow ending late
    assert policy_file._READ.get("followed") is newer
    policy_file._mark_followed(newer, False)
    assert "followed" not in policy_file._READ
    policy_file.reset_for_tests()


def test_a_reader_unfollowed_finds_a_change_by_itself(policy_copy):
    """No follow (no loop, no kqueue): a read stats the file and parses a change, as before."""
    assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == 4
    _replace(policy_copy, policy_copy.read_text(encoding="utf-8").replace("padding_pt: 4", "padding_pt: 8", 1))
    assert policy_file.section("vision_loop")["capture_mask"]["padding_pt"] == 8


def test_the_location_resolves_its_folder_once(monkeypatch):
    found = policy_file.location()
    monkeypatch.setattr(Path, "resolve", lambda *_a, **_k: pytest.fail("resolved on a lookup"))
    assert policy_file.location() == found


# -- 2. the installed apps: scanned once, off the loop ---------------------------------------------

@pytest.fixture
def controller(monkeypatch):
    from backend.system_control import dynamic_app_controller as dac

    # One module by either name (the processor imports it as system_control.*).
    monkeypatch.setitem(sys.modules, "system_control.dynamic_app_controller", dac)
    monkeypatch.setattr(dac.DynamicAppController, "_instance", None, raising=False)
    monkeypatch.setattr(dac.DynamicAppController, "_initialized", False)
    monkeypatch.setattr(dac, "_dynamic_controller", None)
    scans: List[str] = []

    def scan(self):
        scans.append(threading.current_thread().name)
        time.sleep(0.05)
        self.installed_apps_cache = {"textedit": {"name": "TextEdit", "path": "/x/TextEdit.app",
                                                  "bundle_id": "com.apple.TextEdit", "actual_name": "TextEdit"}}
    monkeypatch.setattr(dac.DynamicAppController, "_scan_installed_applications_fast", scan)
    return dac, scans


def test_building_the_controller_scans_nothing(controller):
    dac, scans = controller
    made = dac.get_dynamic_app_controller()
    assert scans == [] and made.installed_apps_cache == {}


def test_the_scan_runs_once_on_a_worker_thread_for_every_asker(controller):
    dac, scans = controller

    async def go():
        loop_thread = threading.current_thread().name
        made = dac.get_dynamic_app_controller()
        await asyncio.gather(*(made.ensure_scanned() for _ in range(5)))
        await made.ensure_scanned()
        return loop_thread, made
    loop_thread, made = asyncio.run(go())
    assert len(scans) == 1 and scans[0] != loop_thread
    assert made.find_app_by_name("TextEdit")["bundle_id"] == "com.apple.TextEdit"


def test_a_lookup_on_the_loop_never_scans_there_and_one_off_it_scans_in_place(controller):
    dac, scans = controller

    async def on_loop():
        made = dac.get_dynamic_app_controller()
        loop_thread = threading.current_thread().name
        assert made.find_app_by_name("TextEdit") is None               # answered from what is known: nothing yet
        await asyncio.shield(made._scan_task)                           # the scan it started
        return loop_thread, made
    loop_thread, made = asyncio.run(on_loop())
    assert scans and scans[0] != loop_thread and made.find_app_by_name("TextEdit") is not None

    made._scanned = False
    scans.clear()
    worker = threading.Thread(target=lambda: made.find_app_by_name("TextEdit"), name="a-worker")
    worker.start()
    worker.join(5)
    assert scans == ["a-worker"]


def test_opening_goes_through_the_one_opener(controller, monkeypatch):
    dac, _ = controller
    from backend.core import desktop_open

    asked = []

    async def open_app(name, **kw):
        asked.append(name)
        return desktop_open.OpenOutcome(name != "Nothing", "app", name,
                                        error="" if name != "Nothing" else "no such application")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    made = dac.get_dynamic_app_controller()
    ok, said = asyncio.run(made.open_app_intelligently("TextEdit"))
    assert ok is True and asked == ["TextEdit"] and said
    ok, said = asyncio.run(made.open_app_intelligently("Nothing"))   # the opener's failure is the answer
    assert ok is False and "no such application" in said
    for gone in ("open_app_by_name", "is_app_running", "get_all_running_apps", "refresh_app_list",
                 "_scan_with_system_profiler"):
        assert not hasattr(made, gone)


def test_the_command_processor_learns_the_apps_in_the_background(controller, monkeypatch):
    dac, scans = controller
    from backend.api import unified_command_processor as ucp
    from backend.ghost_hands import running_apps

    class App:
        def __init__(self, name):
            self.name = name

        def localizedName(self):
            return self.name
    looked: List[int] = []
    monkeypatch.setattr(running_apps, "regular", lambda: looked.append(1) or [App("Notes"), App("‎WhatsApp")])
    learner = ucp.DynamicPatternLearner()                               # no loop: nothing learned or scanned yet
    assert scans == [] and learner._learning is None

    async def go():
        learner.start_learning()
        learner.start_learning()                                        # once
        await learner._learning
    asyncio.run(go())
    assert len(scans) == 1 and looked == [1]                           # learned once, however often asked
    assert {"textedit", "notes", "whatsapp"} <= learner.learned_apps
    assert learner.is_learned_app("WhatsApp")


def test_a_failed_learning_never_raises_and_keeps_what_it_could(controller, monkeypatch):
    dac, _ = controller
    from backend.api import unified_command_processor as ucp
    from backend.ghost_hands import running_apps

    monkeypatch.setattr(running_apps, "regular", lambda: (_ for _ in ()).throw(RuntimeError("LaunchServices")))
    learner = ucp.DynamicPatternLearner()
    asyncio.run(learner.learn_from_system())
    assert "textedit" in learner.learned_apps


# -- 3. a long-lived child, started off the loop ---------------------------------------------------

def test_a_long_lived_child_is_forked_on_a_worker_thread_in_a_session_of_its_own(monkeypatch):
    from backend.core import async_offload

    spawned_on: List[str] = []
    real = subprocess.Popen

    def popen(*args, **kwargs):
        spawned_on.append(threading.current_thread().name)
        return real(*args, **kwargs)
    monkeypatch.setattr(subprocess, "Popen", popen)

    async def go():
        loop_thread = threading.current_thread().name
        proc = await async_offload.spawn_off_loop([sys.executable, "-c", "print('{\"ok\": true}', flush=True)"])
        line = await async_offload.readline_off_loop(proc, timeout_s=10)
        return loop_thread, proc, line
    loop_thread, proc, line = asyncio.run(go())
    proc.wait(10)
    assert spawned_on and spawned_on[0] != loop_thread
    assert line.strip() == b'{"ok": true}'


def test_the_child_has_its_own_group_and_a_silent_one_is_killed_at_the_timeout():
    from backend.core import async_offload

    async def go():
        proc = await async_offload.spawn_off_loop([sys.executable, "-c", "import time; time.sleep(30)"])
        assert os.getpgid(proc.pid) != os.getpgid(0)
        t0 = time.monotonic()
        with pytest.raises(asyncio.TimeoutError):
            await async_offload.readline_off_loop(proc, timeout_s=0.3)
        return proc, time.monotonic() - t0
    proc, took = asyncio.run(go())
    assert proc.wait(10) is not None and took < 5


def test_reaping_never_signals_this_processs_own_group(monkeypatch):
    """A child that shares our group (not started in a session of its own) is
    ended alone: killing the group would end this process."""
    from backend.core import bounded_subprocess

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])   # OUR group
    groups: List[int] = []
    real_killpg = os.killpg

    def killpg(pgid, sig):
        groups.append(pgid)
        return real_killpg(pgid, sig)
    monkeypatch.setattr(os, "killpg", killpg)
    try:
        bounded_subprocess.reap_process_group(proc)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.poll() is not None and os.getpgid(0) not in groups


def test_a_learner_built_before_the_loop_ran_starts_learning_at_its_first_question(controller, monkeypatch):
    dac, scans = controller
    from backend.api import unified_command_processor as ucp
    from backend.ghost_hands import running_apps

    monkeypatch.setattr(running_apps, "regular", lambda: [])
    learner = ucp.DynamicPatternLearner()                               # no loop yet
    assert learner._learning is None and learner.is_learned_app("textedit") is False

    async def go():
        learner.is_learned_app("textedit")                              # the first ask on the loop starts it
        assert learner._learning is not None
        await learner._learning
        return learner.is_learned_app("TextEdit")
    assert asyncio.run(go()) is True and len(scans) == 1
