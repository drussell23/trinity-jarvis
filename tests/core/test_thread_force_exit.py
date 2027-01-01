"""A thread is never left with an exit it cannot take (``thread_manager``).

2026-12-27, three shutdowns of three: the final thread cleanup asked two
idle pool workers (``sight-indicator_0``, ``ov-lifecycle_0``) to exit by
raising ``SystemExit`` inside them. A worker with no work waits in native
code and never takes it, and CPython keeps one interpreter-wide "an
exception is waiting" flag until a thread does. With the flag up, a thread
started under a profile hook (``thread_names`` installs one, to name every
thread) spins at its first call and never runs. The next thread started
was asyncio's own, the one that ends the loop's executor: the kernel waited
on it until the 150 s shutdown deadline ended the process.

Each case runs in a process of its own: a failure is a thread spinning for
the life of its process.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]

_PRELUDE = """
import json, os, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, {repo!r})
from backend.core import thread_manager as tm
threading.setprofile(lambda frame, event, arg: None)     # as thread_names does, for every new thread


def a_new_thread_runs():
    ran = threading.Event()
    cpu = time.process_time()
    threading.Thread(target=ran.set, daemon=True).start()
    ran.wait(1.0)
    return ran.is_set(), round((time.process_time() - cpu) * 1000)


def done(**facts):
    print(json.dumps(facts), flush=True)
    os._exit(0)
"""


def _facts(body: str) -> dict:
    script = _PRELUDE.format(repo=str(REPO)) + body
    out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=60, cwd=str(REPO))
    assert out.returncode == 0 and out.stdout.strip(), out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_an_idle_pool_worker_is_not_asked_to_exit():
    facts = _facts("""
pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sight-indicator")
pool.submit(lambda: None).result()
time.sleep(0.1)
worker = next(t for t in threading.enumerate() if t.name.startswith("sight-indicator"))
idle = tm.waiting_for_pool_work(worker)
t0 = time.monotonic()
ended = tm.force_terminate_thread(worker, timeout=1.0)
took = time.monotonic() - t0
ran, cpu_ms = a_new_thread_runs()
still_works = pool.submit(lambda: 7).result(timeout=2)
done(idle=idle, ended=ended, took=took, ran=ran, cpu_ms=cpu_ms, still_works=still_works)
""")
    assert facts["idle"] is True and facts["ended"] is False
    assert facts["took"] < 0.2, "an idle worker was waited on"
    assert facts["ran"], f"a thread started afterwards never ran ({facts['cpu_ms']} ms of CPU in a second)"
    assert facts["still_works"] == 7


def test_a_busy_pool_worker_is_not_mistaken_for_an_idle_one():
    facts = _facts("""
pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="busy")
release = threading.Event()
pool.submit(release.wait)
time.sleep(0.1)
worker = next(t for t in threading.enumerate() if t.name.startswith("busy"))
done(idle=tm.waiting_for_pool_work(worker), not_a_worker=tm.waiting_for_pool_work(threading.main_thread()))
""")
    assert facts == {"idle": False, "not_a_worker": False}


def test_an_exit_a_thread_never_took_is_withdrawn():
    """A thread waiting in native code (not a pool worker): the exit is asked
    for, not taken in time, and taken back -- the next thread runs, and the
    waiting thread, woken later, is not ended by a stale request."""
    facts = _facts("""
release, survived = threading.Event(), threading.Event()
def waits():
    release.wait()
    for _ in range(1000):
        pass
    survived.set()
waiting = threading.Thread(target=waits, name="waits-in-native-code")
waiting.start()
time.sleep(0.1)
ended = tm.force_terminate_thread(waiting, timeout=0.2)
ran, cpu_ms = a_new_thread_runs()
release.set()
survived.wait(2.0)
done(ended=ended, ran=ran, cpu_ms=cpu_ms, survived=survived.is_set())
""")
    assert facts["ended"] is False
    assert facts["ran"], f"a thread started afterwards never ran ({facts['cpu_ms']} ms of CPU in a second)"
    assert facts["survived"], "a withdrawn exit still ended the thread"


def test_a_thread_running_python_is_still_ended():
    facts = _facts("""
def loops():
    while True:
        time.sleep(0.01)
looping = threading.Thread(target=loops, name="loops")
looping.start()
time.sleep(0.05)
ended = tm.force_terminate_thread(looping, timeout=2.0)
ran, cpu_ms = a_new_thread_runs()
done(ended=ended, ran=ran, cpu_ms=cpu_ms)
""")
    assert facts["ended"] is True and facts["ran"]


def test_the_final_cleanup_leaves_new_threads_able_to_run():
    """The whole path the kernel takes, with the two pools of 2026-12-27."""
    facts = _facts("""
pools = [ThreadPoolExecutor(max_workers=1, thread_name_prefix=p) for p in ("sight-indicator", "ov-lifecycle")]
for pool in pools:
    pool.submit(lambda: None).result()
time.sleep(0.1)
stats = tm.final_thread_cleanup(timeout=2.0, force_terminate=True)
ran, cpu_ms = a_new_thread_runs()
done(ran=ran, cpu_ms=cpu_ms, forced=stats["threads_force_terminated"])
""")
    assert facts["ran"], f"a thread started after the cleanup never ran ({facts['cpu_ms']} ms of CPU in a second)"
    assert facts["forced"] == 0
