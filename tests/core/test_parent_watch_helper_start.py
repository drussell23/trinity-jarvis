"""A process started by a helper on the owner's behalf ends with the owner, not with the helper.

O+V may start the shared embedder for the kernel. O+V leaving must not take it
away under a voice turn; the kernel leaving must.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="a Windows child is never given to another parent")

#: Says its pid once it watches; then, some looks after its own parent changed, whether the watch fired.
CHILD = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
from brainstem import parent_watch
first = os.getppid()
watch = parent_watch.install()
print(os.getpid(), flush=True)
sys.stdin.readline()
while os.getppid() == first:
    time.sleep(0.01)
time.sleep(watch.poll_s * 3)
print("fired" if watch.fired else "watching", flush=True)
time.sleep(60)
"""
#: Starts the child for the owner it was given, and leaves when told.
HELPER = """
import subprocess, sys
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2]])
sys.stdin.readline()
"""


@pytest.fixture
def started(tmp_path):
    """(owner, helper) with the child up; whatever is left is ended after."""
    owner = subprocess.Popen(["/bin/sleep", "60"])
    env = dict(os.environ, JARVIS_PARENT_PID=str(owner.pid), JARVIS_PARENT_WATCH_POLL_S="0.25",
               JARVIS_PARENT_WATCH_LOG=str(tmp_path / "watch.log"), JARVIS_PARENT_WATCH_GRACE_S="1")
    helper = subprocess.Popen([sys.executable, "-c", HELPER, CHILD, str(ROOT)], env=env, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    child = int(helper.stdout.readline())
    yield owner, helper
    for proc in (owner, helper):
        proc.kill()
        proc.wait()
    try:
        os.kill(child, 9)
    except ProcessLookupError:
        pass


@pytest.mark.parametrize("declared, says", [("own parent", ["reparented"]), ("another", [])])
def test_a_new_parent_counts_only_when_the_old_one_was_the_owner(monkeypatch, declared, says):
    """Told by the parent's id alone: the old number may already be somebody else's, and alive."""
    sys.path.insert(0, str(ROOT))
    from brainstem import parent_watch
    first, looks, said = os.getppid(), [], []
    watch = parent_watch.ParentWatch(first if declared == "own parent" else os.getpid())
    monkeypatch.setattr(watch, "poll_s", 0.001)
    monkeypatch.setattr(watch, "_fire", lambda why: said.append(why.split(":")[0]))

    def alive(_pid):
        looks.append(1)
        if len(looks) == 3:
            watch._fired.set()
        return True
    monkeypatch.setattr(parent_watch, "_parent_is_alive", alive)
    monkeypatch.setattr(parent_watch.os, "getppid", lambda: first + 1)
    watch._watch_ppid()
    assert said == says


def test_the_helper_leaving_ends_nothing_and_the_owner_leaving_does(started):
    owner, helper = started
    os.write(helper.stdin.fileno(), b"\n")
    helper.stdin.close()
    helper.wait(10)
    assert helper.stdout.readline().strip() == "watching"
    owner.kill()
    owner.wait()
    assert helper.stdout.read() == ""       # the end of the pipe: the child has ended
