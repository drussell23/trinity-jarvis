"""What a returning cockpit missed, said exactly (Item 5 part 3, audit 2026-12-01).

The bridge kept what nobody heard only while NO cockpit was attached: one
that left while another stayed came back to a silent gap, a daemon restart
was not told apart from a quiet stretch, and a cockpit joining mid-operation
saw its middle with no start.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.battle_test import cockpit_attach as ca
from backend.core.ouroboros.battle_test import cockpit_outbox as co
from backend.core.ouroboros.battle_test import replay_ring as rr

REPLAY = {"kinds": ["line", "markup"], "max_frames": 4, "ttl_s": 100, "opening_lines": 2, "first_frame_wait_s": 3}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def ring(**kw) -> rr.ReplayRing:
    clock = kw.pop("clock", Clock())
    return rr.ReplayRing("run-a", max_frames=kw.pop("max_frames", 4), ttl_s=kw.pop("ttl_s", 100.0),
                         kinds=frozenset({"line", "markup"}), clock=clock)


def lines(n: int, r: rr.ReplayRing) -> None:
    for i in range(1, n + 1):
        r.append({"type": "line", "text": f"l{i}"})


def texts(caught: rr.Catchup) -> List[str]:
    return [f["text"] for f in caught.frames]


# ------------------------------------------------------------------ the policy
@pytest.fixture
def held(monkeypatch):
    section = {"replay": json.loads(json.dumps(REPLAY))}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: json.loads(json.dumps(section)) if n == "command_plane" else real(n, *a, **k))
    rr.reset_for_tests()
    yield section["replay"]
    rr.reset_for_tests()


def test_the_shipped_policy_holds():
    rr.reset_for_tests()
    found = rr.policy()
    assert found is not None and {"line", "markup"} <= found["kinds"] and "telemetry" not in found["kinds"]
    assert found["max_frames"] >= 1 and found["ttl_s"] > 0 and found["first_frame_wait_s"] > 0


@pytest.mark.parametrize("change", [
    {"kinds": []}, {"kinds": "line"}, {"kinds": [""]}, {"max_frames": 0}, {"max_frames": True},
    {"opening_lines": -1}, {"ttl_s": 0}, {"ttl_s": "long"}, {"ttl_s": True}, {"first_frame_wait_s": False},
])
def test_a_replay_policy_that_does_not_hold_keeps_nothing_and_says_so_once(held, caplog, change):
    held.update(change)
    with caplog.at_level("WARNING"):
        assert rr.policy() is None and rr.make("run") is None and rr.policy() is None
    assert len([r for r in caplog.records if "does not hold" in r.getMessage()]) == 1


def test_no_opening_lines_is_allowed(held):
    held["opening_lines"] = 0
    assert rr.policy()["opening_lines"] == 0


# ------------------------------------------------------------------ the ring
def test_history_is_numbered_contiguously_and_state_is_not_kept():
    r = ring()
    first = r.append({"type": "line", "text": "a"})
    assert r.append({"type": "telemetry"}) is None                         # state: re-sent, never kept
    assert r.append({"type": "markup", "text": "x", "addressed": True}) is None   # someone's private answer
    second = r.append({"type": "markup", "text": "b", "addressed": False})
    assert (first["seq"], second["seq"]) == (1, 2) and first["daemon_session"] == "run-a"
    assert r.snapshot() == {"session": "run-a", "kept": 2, "next_seq": 3, "heard_through": 0}


def test_a_returning_cockpit_gets_exactly_what_it_missed():
    r = ring()
    lines(3, r)
    caught = r.since({"daemon_session": "run-a", "seq": 1})
    assert texts(caught) == ["l2", "l3"] and caught.lost == 0 and caught.reset is False
    assert all(f["backlogged"] is True and f["addressed"] is False and f["ts"] == 1000.0 for f in caught.frames)
    assert texts(r.since({"daemon_session": "run-a", "seq": 3})) == []


def test_what_the_bound_let_go_is_counted_exactly():
    r = ring(max_frames=4)
    lines(10, r)                                                           # 1..6 let go
    caught = r.since({"daemon_session": "run-a", "seq": 2})
    assert texts(caught) == ["l7", "l8", "l9", "l10"] and caught.lost == 4      # 3, 4, 5, 6


def test_what_aged_out_is_counted_exactly():
    clock = Clock()
    r = ring(clock=clock, ttl_s=10.0)
    lines(2, r)
    clock.now += 20
    lines(1, r)
    caught = r.since({"daemon_session": "run-a", "seq": 0})
    assert texts(caught) == ["l1"] and caught.lost == 2


def test_with_nothing_kept_the_loss_is_counted_to_the_end():
    clock = Clock()
    r = ring(clock=clock, ttl_s=10.0)
    lines(3, r)
    clock.now += 20
    caught = r.since({"daemon_session": "run-a", "seq": 1})
    assert caught.frames == () and caught.lost == 2


def test_a_cockpit_of_another_run_is_told_the_organism_restarted_and_gets_what_no_one_heard():
    r = ring()
    lines(4, r)
    r.heard(2)
    caught = r.since({"daemon_session": "run-old", "seq": 99})
    assert caught.reset is True and texts(caught) == ["l3", "l4"]


def test_a_new_cockpit_gets_what_no_cockpit_heard_and_no_reset():
    r = ring()
    lines(3, r)
    r.heard(3)
    assert r.since(None) == rr.Catchup((), 0, False)
    lines(1, r)
    assert texts(r.since({})) == ["l1"]
    r.heard(1)                                                             # an older word does not take it back
    assert r.snapshot()["heard_through"] == 3


@pytest.mark.parametrize("claim", [
    {"daemon_session": "run-a", "seq": "3"}, {"daemon_session": "run-a", "seq": True},
    {"daemon_session": "", "seq": 1}, {"daemon_session": 7, "seq": 1}, ["run-a", 1], "run-a",
])
def test_a_resume_claim_not_of_its_shape_is_read_as_none(claim):
    r = ring()
    lines(2, r)
    caught = r.since(claim)
    assert caught.reset is False and texts(caught) == ["l1", "l2"]


def test_a_seq_past_the_end_is_read_as_the_end_and_a_negative_one_as_the_start():
    r = ring()
    lines(2, r)
    assert r.since({"daemon_session": "run-a", "seq": 50}) == rr.Catchup((), 0, False)
    negative = r.since({"daemon_session": "run-a", "seq": -4})
    assert texts(negative) == ["l1", "l2"] and negative.lost == 0


def test_what_is_missing_is_said_before_the_history():
    assert rr.notices(rr.Catchup((), 0, False)) == []
    said = rr.notices(rr.Catchup((), 3, True))
    assert "restarted" in said[0] and "3 line(s)" in said[1]


# ------------------------------------------------------------------ the operations in flight
def test_a_joining_cockpit_is_shown_how_each_running_operation_began(monkeypatch):
    from backend.core.ouroboros.battle_test import op_block_buffer as obb
    buf = obb.OpBlockBuffer(capacity=8)
    buf.start_op("op-1")
    for line in ("⏺ Sensor: TestFailure", "goal: fix test_x", "reading a.py"):
        buf.append("op-1", line)
    monkeypatch.setattr(obb, "get_default_buffer", lambda: buf)
    [op] = rr.active_ops_snapshot(2)
    assert op["op_id"] == "op-1" and op["opening"] == ["⏺ Sensor: TestFailure", "goal: fix test_x"]
    assert op["age_s"] >= 0 and op["state"] and op["ref"]
    assert rr.active_ops_snapshot(0)[0]["opening"] == []


def test_without_a_buffer_there_is_no_snapshot_and_no_fault(monkeypatch):
    from backend.core.ouroboros.battle_test import op_block_buffer as obb
    monkeypatch.setattr(obb, "get_default_buffer", lambda: (_ for _ in ()).throw(RuntimeError("no")))
    assert rr.active_ops_snapshot(3) == []


def test_the_cockpit_draws_what_was_already_running():
    from backend.core.ouroboros.cli import ov

    class Console:
        def __init__(self):
            self.lines: List[str] = []

        def print(self, text="", **kw):
            self.lines.append(str(text))
    console = Console()
    drawn = ov._render_active_ops(console, [
        {"summary": "fix [b]x[/b]", "age_s": 42.7, "opening": ["⏺ Sensor: TestFailure", "", 3]},
        {"op_id": "op-2", "age_s": True}, {"summary": ""}, "junk",
    ])
    assert drawn == 2
    assert console.lines == ["[dim]⏺ already running: fix \\[b]x\\[/b] · started 42 s ago[/dim]",
                             "  ⏺ Sensor: TestFailure", "[dim]⏺ already running: op-2[/dim]"]
    assert ov._render_active_ops(console, None) == 0


# ------------------------------------------------------------------ through the bridge
class Writer:
    def __init__(self) -> None:
        self.wrote: List[bytes] = []
        self.flowing = asyncio.Event()
        self.flowing.set()
        self.broken = False
        self.closed = False
        self.transport = self

    def get_write_buffer_size(self):
        return 0

    def get_write_buffer_limits(self):
        return (0, 1 << 20)

    def write(self, data: bytes) -> None:
        if self.broken:
            raise BrokenPipeError()
        self.wrote.append(data)

    async def drain(self) -> None:
        await self.flowing.wait()
        if self.broken:
            raise ConnectionResetError()

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    def frames(self) -> List[dict]:
        return [json.loads(line) for chunk in self.wrote for line in chunk.decode().splitlines() if line]


@pytest.fixture
def bridge(tmp_path):
    rr.reset_for_tests()
    return ca.CockpitAttachBridge(path=tmp_path / "c.sock")


def attach_held(b, w) -> co.Outbox:
    box = co.Outbox(w, co.policy(), on_fault=lambda: b._drop(w), held=True)
    if b._ring is not None:
        box.live_from = b._ring.next_seq                                   # as the bridge registers it
    b._outboxes[w] = box
    box.start()
    b._clients.add(w)
    return box


def test_a_broadcast_is_numbered_and_heard_and_an_addressed_one_is_not(bridge):
    async def go():
        bridge._loop = asyncio.get_running_loop()
        w = Writer()
        bridge._clients.add(w)
        bridge._broadcast({"type": "markup", "text": "for all"})
        from backend.core.ouroboros.battle_test.attach_session import session_scope
        bridge._sessions["s-1"] = w
        with session_scope("s-1"):
            bridge._broadcast({"type": "markup", "text": "for s-1"})
        return w.frames(), bridge._ring.snapshot()
    frames, snap = asyncio.run(go())
    assert frames[0]["seq"] == 1 and frames[0]["daemon_session"] == bridge._ring.session
    assert "seq" not in frames[1] and snap["kept"] == 1 and snap["heard_through"] == 1


def test_with_no_one_attached_a_frame_is_kept_but_not_heard(bridge):
    bridge.publish_line("while away")
    assert bridge._ring.snapshot()["kept"] == 1 and bridge._ring.snapshot()["heard_through"] == 0


def test_a_finished_blocks_lines_are_history_too(bridge, monkeypatch):
    from backend.core.ouroboros.ui import block_protocol as bp
    w = Writer()
    bridge._clients.add(w)
    block = type("B", (), {"final": True, "id": "b1"})()
    monkeypatch.setattr(bp, "encode_frame", lambda b: b"")
    monkeypatch.setattr(bp, "fit", lambda b: type("F", (), {"lines": ["⏺ done", "  ok"]})())
    bridge._broadcast_block(block)
    assert [f["seq"] for f in w.frames()] == [1, 2] and bridge._ring.snapshot()["heard_through"] == 2


def test_the_catch_up_lands_ahead_of_what_was_held_and_says_what_is_missing(bridge):
    async def go():
        bridge._loop = asyncio.get_running_loop()
        for n in range(3):
            bridge._number({"type": "line", "text": f"old {n}"})
        w = Writer()
        attach_held(bridge, w)
        bridge._broadcast({"type": "line", "text": "live while held"})      # queued behind the catch-up
        await asyncio.sleep(0.05)                                          # the read loop waits for its first frame
        ok = await bridge._catch_up(w, {"daemon_session": "run-before", "seq": 9})
        await asyncio.sleep(0.05)
        return ok, w.frames(), bridge._outboxes[w].held
    ok, frames, held_after = asyncio.run(go())
    assert ok and held_after is False
    assert "restarted" in frames[0]["text"] and frames[0]["addressed"] is True
    assert [f["text"] for f in frames[1:]] == ["old 0", "old 1", "old 2", "live while held"]


def test_a_returning_cockpit_is_told_exactly_how_much_was_not_kept(bridge):
    bridge._ring = rr.ReplayRing("run-a", max_frames=2, ttl_s=100.0, kinds=frozenset({"line"}))

    async def go():
        bridge._loop = asyncio.get_running_loop()
        for n in range(5):
            bridge._number({"type": "line", "text": f"l{n + 1}"})
        w = Writer()
        attach_held(bridge, w)
        await bridge._catch_up(w, {"daemon_session": "run-a", "seq": 1})
        return w.frames()
    frames = asyncio.run(go())
    assert "2 line(s)" in frames[0]["text"] and [f["text"] for f in frames[1:]] == ["l4", "l5"]


def test_with_nothing_held_or_no_ring_there_is_no_catch_up(bridge):
    async def go():
        bridge._number({"type": "line", "text": "kept"})
        w = Writer()
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)              # not held: too late to be in order
        bridge._outboxes[w] = box
        first = await bridge._catch_up(w, None)
        bridge._ring = None
        second = await bridge._catch_up(Writer(), None)
        return first, second, w.wrote
    assert asyncio.run(go()) == (True, True, [])


def test_a_socket_that_fails_during_the_catch_up_lets_the_cockpit_go(bridge):
    async def go():
        bridge._number({"type": "line", "text": "old"})
        w = Writer()
        attach_held(bridge, w)
        w.broken = True
        ok = await bridge._catch_up(w, None)
        return ok, w in bridge._clients
    assert asyncio.run(go()) == (False, False)


def test_a_subscriber_that_never_says_where_it_left_off_is_sent_live_output_unheld(bridge):
    async def go():
        w = Writer()
        box = attach_held(bridge, w)
        bridge._release_unspoken(w)
        bridge._release_unspoken(Writer())                                 # one that is gone: nothing to do
        return box.held
    assert asyncio.run(go()) is False


def test_the_hydration_says_which_run_and_what_is_running(bridge, monkeypatch):
    monkeypatch.setattr(rr, "active_ops_snapshot", lambda n: [{"op_id": "op-1", "opening": [], "n": n}])
    payload = bridge._hydration_payload()
    assert payload["daemon_session"] == bridge._ring.session and payload["active_ops"][0]["n"] == 6
    bridge._ring = None
    assert bridge._hydration_payload()["daemon_session"] == ""


# ------------------------------------------------------------------ the client's resume point
def test_a_client_remembers_the_newest_numbered_frame_per_socket(tmp_path):
    ca._LAST_SEEN.clear()
    c = ca.CockpitAttachClient(path=tmp_path / "a.sock")
    for frame in ({"seq": 3, "daemon_session": "run-a"}, {"seq": 2, "daemon_session": "run-a"},
                  {"seq": True, "daemon_session": "run-a"}, {"seq": 9}, {"seq": 5, "daemon_session": ""}):
        c._note_seen(frame)
    assert ca._LAST_SEEN[c._seen_key()] == ("run-a", 3)
    c._note_seen({"seq": 1, "daemon_session": "run-b"})                   # another run starts over
    assert ca._LAST_SEEN[c._seen_key()] == ("run-b", 1)
    other = ca.CockpitAttachClient(path=tmp_path / "a.sock")
    other.session_id = "another-terminal"
    other._note_seen({"seq": 9, "daemon_session": "run-b"})
    assert ca._LAST_SEEN[c._seen_key()] == ("run-b", 1)                   # each cockpit its own point


def test_a_client_says_where_it_left_off_or_nothing(tmp_path):
    ca._LAST_SEEN.clear()
    c = ca.CockpitAttachClient(path=tmp_path / "a.sock")
    c._writer = Writer()
    c.connected = True
    assert c.send_resume() is True and "resume" not in c._writer.frames()[0]
    ca._LAST_SEEN[c._seen_key()] = ("run-a", 7)
    c.send_resume()
    assert c._writer.frames()[1]["resume"] == {"daemon_session": "run-a", "seq": 7}
    assert c._writer.frames()[1]["type"] == "resume"
    c.connected = False
    assert c.send_resume() is False


# ------------------------------------------------------------------ end to end, over a real socket
async def until(check, tries: int = 400) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


@pytest.fixture
def one_terminal(monkeypatch):
    """Every cockpit the test makes is the SAME terminal, named (JARVIS_COCKPIT_ID).
    A cockpit's identity is its terminal's; a run without one (a comparison, a CI
    machine) would otherwise give a cockpit that leaves and the one that comes
    back different random ids."""
    monkeypatch.setenv("JARVIS_COCKPIT_ID", "the-terminal-that-returns")


def test_a_cockpit_that_left_while_another_stayed_gets_exactly_what_it_missed_in_order(one_terminal):
    """The audit's case: before, what was said to the cockpit that stayed was
    kept for no one, and the one that came back saw a gap it was not told of."""
    folder = tempfile.mkdtemp(prefix="ovr", dir="/tmp")
    sock = Path(folder) / "a.sock"
    ca._LAST_SEEN.clear()

    async def go():
        b = ca.CockpitAttachBridge(path=sock, truth_provider=lambda: {}, truth_paths=lambda: [])
        assert await b.start()
        heard_a: List[str] = []
        a = ca.CockpitAttachClient(path=sock, on_line=heard_a.append)
        stays = ca.CockpitAttachClient(path=Path(folder) / "a.sock")
        stays.session_id = "the-one-that-stays"                            # another cockpit (another terminal)
        assert await a.connect() and await stays.connect()
        await until(lambda: len(b._spoke) == 2)
        b._broadcast({"type": "line", "text": "before"})
        assert await until(lambda: heard_a == ["before"])
        await a.close()
        await until(lambda: len(b._clients) == 1)
        for n in range(3):
            b._broadcast({"type": "line", "text": f"while away {n}"})      # said to the one that stayed
        heard_again: List[str] = []
        back = ca.CockpitAttachClient(path=sock, on_line=heard_again.append)
        assert await back.connect()
        await until(lambda: len(heard_again) == 3)
        b._broadcast({"type": "line", "text": "after"})
        await until(lambda: len(heard_again) == 4)
        await back.close()
        await stays.close()
        await b.stop()
        return heard_again
    try:
        assert asyncio.run(go()) == ["while away 0", "while away 1", "while away 2", "after"]
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_a_cockpit_that_returns_to_a_restarted_organism_is_told_so():
    folder = tempfile.mkdtemp(prefix="ovr", dir="/tmp")
    sock = Path(folder) / "a.sock"
    ca._LAST_SEEN.clear()

    async def go():
        heard: List[str] = []

        def on_markup(text, *a, **k):
            heard.append(str(text))
        b = ca.CockpitAttachBridge(path=sock, truth_provider=lambda: {}, truth_paths=lambda: [])
        assert await b.start()
        c = ca.CockpitAttachClient(path=sock, on_markup=on_markup)
        ca._LAST_SEEN[c._seen_key()] = ("a-run-that-is-gone", 40)
        assert await c.connect()
        await until(lambda: any("restarted" in h for h in heard))
        await c.close()
        await b.stop()
        return heard
    try:
        assert any("restarted since this cockpit last saw it" in h for h in asyncio.run(go()))
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def test_a_frame_sent_only_to_a_cockpit_still_catching_up_is_not_heard(bridge):
    async def go():
        bridge._loop = asyncio.get_running_loop()
        bridge._number({"type": "line", "text": "while no one was here"})
        held_w = Writer()
        attach_held(bridge, held_w)
        bridge._broadcast({"type": "line", "text": "live, held"})
        before = bridge._ring.snapshot()["heard_through"]
        listening = Writer()
        bridge._clients.add(listening)                                     # one that takes live output
        bridge._broadcast({"type": "line", "text": "live, heard"})
        return before, bridge._ring.snapshot()["heard_through"]
    assert asyncio.run(go()) == (0, 3)


def test_a_catch_up_stops_where_live_output_began():
    r = ring(max_frames=10)
    lines(5, r)
    caught = r.since({"daemon_session": "run-a", "seq": 1}, before=4)
    assert texts(caught) == ["l2", "l3"] and caught.lost == 0
    assert texts(r.since(None, before=3)) == ["l1", "l2"]
    assert r.since({"daemon_session": "run-a", "seq": 1}, before=99).frames[-1]["text"] == "l5"


def test_what_was_let_go_before_live_output_began_is_counted_up_to_there():
    r = ring(max_frames=2)
    lines(6, r)                                                            # 1..4 let go; 5, 6 kept
    caught = r.since({"daemon_session": "run-a", "seq": 1}, before=3)
    assert caught.frames == () and caught.lost == 1                        # only seq 2 is this cockpit's to miss


def test_what_a_new_cockpit_caught_up_on_is_heard_and_not_given_to_the_next(bridge):
    async def go():
        bridge._loop = asyncio.get_running_loop()
        for n in range(2):
            bridge._number({"type": "line", "text": f"unheard {n}"})
        first, second = Writer(), Writer()
        attach_held(bridge, first)
        await bridge._catch_up(first, None)
        attach_held(bridge, second)
        await bridge._catch_up(second, None)
        return bridge._ring.snapshot()["heard_through"], first.frames(), second.frames()
    heard, first, second = asyncio.run(go())
    assert heard == 2 and [f["text"] for f in first] == ["unheard 0", "unheard 1"] and second == []


def test_the_whole_hydration_carries_what_is_running(monkeypatch):
    from backend.core.ouroboros.cli import ov
    printed: List[str] = []

    class Console:
        def print(self, text="", **kw):
            printed.append(str(getattr(text, "plain", text)))
    ov._render_hydration(Console(), {"status": {}, "model": "m", "truth": {},
                                     "active_ops": [{"summary": "fixing a flaky test", "opening": []}]})
    assert any("already running: fixing a flaky test" in line for line in printed)


def test_over_a_real_socket_output_sent_while_a_cockpit_is_held_reaches_it_once_after_its_catch_up():
    """The registration point decides where the catch-up stops: before it,
    frames are history; from it, they are queued live. Drives the real
    handshake on a raw socket so the moment between attach and first frame is
    the test's to choose."""
    folder = tempfile.mkdtemp(prefix="ovr", dir="/tmp")
    sock = Path(folder) / "a.sock"

    async def go():
        b = ca.CockpitAttachBridge(path=sock, truth_provider=lambda: {}, truth_paths=lambda: [])
        assert await b.start()
        b._number({"type": "line", "text": "before attach"})
        reader, writer = await asyncio.open_unix_connection(path=str(sock))
        hydration = json.loads(await reader.readline())
        await until(lambda: len(b._outboxes) == 1)
        b._broadcast({"type": "line", "text": "while held"})                # sent live, held
        writer.write((json.dumps({"type": "resume", "session": "raw-1"}) + "\n").encode())
        await writer.drain()
        got: List[str] = []
        while len(got) < 2:
            frame = json.loads(await asyncio.wait_for(reader.readline(), 3))
            if frame.get("type") == "line":
                got.append(frame["text"])
        await asyncio.sleep(0.1)
        extra = []
        try:
            while True:
                extra.append(json.loads(await asyncio.wait_for(reader.readline(), 0.2)))
        except asyncio.TimeoutError:
            pass
        writer.close()
        await b.stop()
        return hydration["daemon_session"] == b._ring.session, got, [f for f in extra if f.get("type") == "line"]
    try:
        same, got, extra = asyncio.run(go())
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    assert same and got == ["before attach", "while held"] and extra == []
