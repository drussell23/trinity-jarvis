"""Link presence: the Body/Engine link's state, readable by other processes."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from backend.core.ouroboros.governance import link_presence as lp
from backend.core.ouroboros.governance import link_session as ls


def test_a_live_link_process_publishes_and_is_believed(tmp_path: Path) -> None:
    pub = lp.PresencePublisher(side="client", directory=tmp_path)
    loop = ls.LinkSessionLoop(ls.SessionConfig(node_id="mbp", session_id="s", peer_host="5090"),
                              on_state=pub.on_state)
    loop._transition(ls.SessionState.HANDSHAKING, "dial")
    [p] = lp.read_presences(tmp_path)
    assert p.alive and p.state == "handshaking" and not p.connected and p.peer_host == "5090"
    loop.on_welcome({"node_id": "engine", "session_id": "s", "lamport": 1, "last_applied": 0})
    [p] = lp.read_presences(tmp_path)
    assert p.connected and p.peer_node == "engine" and p.state == "active"
    loop.park("wifi dropped")
    [p] = lp.read_presences(tmp_path)
    assert not p.connected and p.reason == "wifi dropped"
    pub.clear()
    assert lp.read_presences(tmp_path) == []


def test_a_dead_link_process_reads_stale_and_is_swept(tmp_path: Path) -> None:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    (tmp_path / f"{child.pid}.json").write_text(json.dumps(
        {"pid": child.pid, "side": "client", "state": "active", "since": 1}))
    [p] = lp.read_presences(tmp_path)
    assert p.stale and not p.connected                          # SIGKILLed link: not an Engine
    lp.PresencePublisher(side="client", directory=tmp_path)    # the next publisher sweeps it
    assert lp.read_presences(tmp_path) == []


def test_a_reused_pid_is_not_the_link_that_wrote_the_record(tmp_path: Path) -> None:
    (tmp_path / f"{os.getpid()}.json").write_text(json.dumps(
        {"pid": os.getpid(), "process_start": 1.0, "side": "client", "state": "active", "since": 1}))
    [p] = lp.read_presences(tmp_path)
    try:
        import psutil  # noqa: F401
        assert p.stale
    except ImportError:
        assert p.alive                                          # without psutil only liveness is checked


def test_an_observer_that_raises_never_breaks_the_link(tmp_path: Path) -> None:
    def bad(*_a: object) -> None:
        raise RuntimeError("observer")
    loop = ls.LinkSessionLoop(ls.SessionConfig(node_id="n", session_id="s"), on_state=bad)
    loop.park("x")
    assert loop.state is ls.SessionState.PARKED


def test_garbage_and_signature(tmp_path: Path) -> None:
    (tmp_path / "junk.json").write_text("{not json")
    assert lp.read_presences(tmp_path) == []
    a = lp.signature(tmp_path)
    lp.PresencePublisher(side="server", directory=tmp_path).publish(state="resuming")
    assert lp.signature(tmp_path) != a
    assert lp.read_presences(tmp_path)[0].connected            # the server's steady connected state
