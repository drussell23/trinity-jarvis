"""Small seams of the voice daemon's wiring: lanes from the host topology,
the honest line when no local brain exists, non-durable voice frames, and the
HUD voice never rendering Daniel to a file."""
from __future__ import annotations

import ast
import re
from pathlib import Path

from backend.core import host_topology as ht
from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading
from backend.core.ouroboros.governance import link_session as ls
from backend.core.ouroboros.governance import provider_topology as pt
from backend.core.voice_brain_lane import BrainFault

REPO = Path(__file__).resolve().parents[2]


def _reading(jprime: str) -> TopologyReading:
    return TopologyReading(HostRole.MAC_STANDALONE, "darwin", False, AudioEvidence(True, 1, 1),
                           EngineEvidence(False, jprime_state=jprime))


def test_lanes_come_from_the_measured_topology() -> None:
    ht.reset_host_topology()
    assert pt.host_lanes()["measured"] is False and pt.local_lane_available()   # unknown claims nothing
    r = ht.get_host_topology()
    r._reading = _reading("down")
    assert pt.local_lane_available() is False and pt.host_lanes()["doubleword"] is True
    r._reading = _reading("serving")
    assert pt.local_lane_available() is True
    ht.reset_host_topology()


def test_no_promise_of_a_local_brain_that_is_not_there() -> None:
    for kind in ("lane_off", "economic", "unreachable", "breaker_open"):
        f = BrainFault(kind)
        assert "local one" in f.spoken
        assert "local one" not in f.spoken_without_local and "isn't reachable" in f.spoken_without_local


def test_voice_frames_are_not_durable_and_need_a_live_link() -> None:
    loop = ls.LinkSessionLoop(ls.SessionConfig(node_id="e", session_id="s"))
    assert loop.send_voice({"voice": {"type": "speak"}}) is False           # not connected
    loop._transition(ls.SessionState.ACTIVE, "test")
    before = loop.outbox.stats().to_dict()
    assert loop.send_voice({"voice": {"type": "speak", "text": "hi"}}) is True
    assert loop.outbox.stats().to_dict() == before                         # never spilled for replay
    assert loop.queue.depth >= 1


def test_the_hud_voice_never_renders_daniel_to_a_file() -> None:
    src = (REPO / "backend" / "main.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "create_subprocess_exec":
            args = [a.value for a in node.args if isinstance(a, ast.Constant)]
            if args and args[0] == "say":
                assert "-o" not in args, "say -o writes a system voice to disk (macOS SLA §2F)"
            assert not (args and args[0] == "afplay"), "afplay implies a rendered voice file"
    assert "mac_audio_daemon import speak" in src
