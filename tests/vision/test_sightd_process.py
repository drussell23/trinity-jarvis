"""jarvis-sightd as a program: it serves only for a living parent, and says why when it will not.

Run with ``--offline``: its source captures nothing, so no screen is read and no permission is asked.
"""
from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from tests import native_products

pytestmark = pytest.mark.native("jarvis-sightd")

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "JARVIS-Apple" / "JARVISKit"
WAIT_S = 20.0
DEADLINE_MS = 5000


@pytest.fixture
def folder():
    made = tempfile.mkdtemp(prefix="sd-", dir="/tmp")            # a Unix socket's path is short
    yield Path(made)
    shutil.rmtree(made, ignore_errors=True)


@pytest.fixture
def started():
    running = []

    def start(folder, parent, *extra):
        command = [str(native_products.product("jarvis-sightd")), "run", "--offline", "--dir", str(folder),
                   "--parent", str(parent), "--stale-after-ms", "2000", "--exit-deadline-ms", str(DEADLINE_MS),
                   "--max-frame-bytes", "65536", "--max-streams", "3", *extra]
        running.append(subprocess.Popen(command, stderr=subprocess.PIPE, text=True))
        return running[-1]
    yield start
    for process in running:
        if process.poll() is None:
            process.kill()
        process.communicate()


def serving(process) -> None:
    line = process.stderr.readline()
    assert "serving" in line and "nothing is captured" in line, line


@pytest.fixture
def parent():
    process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    yield process
    if process.poll() is None:
        process.kill()
    process.wait()
    process.stdin.close()


def test_it_ends_with_its_parent_however_that_died(started, folder, parent):
    daemon = started(folder, parent.pid)
    serving(daemon)
    parent.kill()
    parent.wait()
    began = time.monotonic()
    assert daemon.wait(WAIT_S) == 0
    assert time.monotonic() - began < DEADLINE_MS / 1000           # in order, not by the deadline
    assert "exited" in daemon.stderr.read()
    assert not (folder / "sightd.sock").exists()


def test_a_parent_already_gone_ends_it_at_once(started, folder, parent):
    parent.kill()
    parent.wait()
    assert started(folder, parent.pid).wait(WAIT_S) == 0


def test_asked_to_stop_it_stops_in_order(started, folder):
    daemon = started(folder, os.getpid())
    serving(daemon)
    daemon.send_signal(signal.SIGTERM)
    assert daemon.wait(WAIT_S) == 0
    assert not (folder / "sightd.sock").exists()


def test_a_second_one_says_another_serves_and_the_first_stays(started, folder):
    first = started(folder, os.getpid())
    serving(first)
    second = started(folder, os.getpid())
    assert second.wait(WAIT_S) == 75
    assert "another jarvis-sightd already serves" in second.stderr.read()
    assert first.poll() is None and (folder / "sightd.sock").exists()


def test_wrong_use_and_a_bad_key_are_named(started, folder):
    wrong = started(folder, os.getpid(), "--nonsense", "1")
    assert wrong.wait(WAIT_S) == 64 and "--nonsense" in wrong.stderr.read()
    (folder / "channel.key").write_text("not a key")
    bad = started(folder, os.getpid())
    assert bad.wait(WAIT_S) == 78 and "channel.key" in bad.stderr.read()


def test_each_daemon_is_stale_only_for_the_targets_it_is_made_of():
    """The artifact's folders are the package's own dependency lists: one missing here would leave an old build running."""
    from backend.core import native_build

    manifest = (PACKAGE / "Package.swift").read_text(encoding="utf-8")
    targets = {}
    for chunk in re.split(r"\n        \.(?=(?:target|executableTarget|testTarget|binaryTarget)\()", manifest)[1:]:
        name = re.search(r'name: "([^"]+)"', chunk).group(1)
        targets[name] = set(re.findall(r'"([A-Za-z-]+)"', chunk)) - {name}

    def reach(name, seen):
        for other in targets[name] & set(targets):
            if other not in seen:
                reach(other, seen | {other})
                seen |= {other} | reach(other, set(seen) | {other})
        return seen

    for artifact in (native_build.audio_daemon(), native_build.sight_daemon()):
        made_of = {t for t in reach(artifact.name, {artifact.name}) if (PACKAGE / "Sources" / t).is_dir()}
        listed = {p.name for p in artifact.sources if p.parent == PACKAGE / "Sources"}
        assert listed == made_of, artifact.name
        assert all(p.exists() for p in artifact.sources), artifact.name
