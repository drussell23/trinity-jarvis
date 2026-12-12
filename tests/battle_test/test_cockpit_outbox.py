"""Each cockpit's frames: replies first, bounded, and a slow reader slows only itself (Item 5 part 2).

The bridge wrote every frame straight into each cockpit's socket buffer: a
cockpit that read slowly made the organism buffer for it without bound, and a
reply to its own command waited behind every stream line queued before it.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.battle_test import cockpit_outbox as co
from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachBridge

OUTBOUND = {"control": ["prompt", "transcript"], "truth": ["truth", "hydration"],
            "max_stream_frames": 3, "max_priority_frames": 2}


@pytest.fixture
def held(monkeypatch):
    section = {"outbound": json.loads(json.dumps(OUTBOUND))}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: json.loads(json.dumps(section)) if n == "command_plane" else real(n, *a, **k))
    co.reset_for_tests()
    yield section["outbound"]
    co.reset_for_tests()


class Transport:
    """The socket's buffer: what was written and not yet taken by the reader."""

    def __init__(self, writer: "Writer", high: int) -> None:
        self.writer, self.high = writer, high

    def get_write_buffer_size(self) -> int:
        return 0 if self.writer.flowing.is_set() else self.writer.unread

    def get_write_buffer_limits(self):
        return (self.high // 4, self.high)


class Writer:
    """A cockpit's socket: what was written, and a reader that keeps up
    (flowing) or does not; its transport reports the unread bytes."""

    def __init__(self, *, flowing: bool = True, high: int = 4) -> None:
        self.wrote: List[bytes] = []
        self.unread = 0
        self.flowing = asyncio.Event()
        if flowing:
            self.flowing.set()
        self.broken = False
        self.closed = False
        self.transport = Transport(self, high)

    def write(self, data: bytes) -> None:
        if self.broken:
            raise BrokenPipeError()
        self.wrote.append(data)
        if not self.flowing.is_set():
            self.unread += len(data)

    async def drain(self) -> None:
        await self.flowing.wait()
        self.unread = 0
        if self.broken:
            raise ConnectionResetError()

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


def run(coro):
    return asyncio.run(coro)


async def until(check, tries: int = 300) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


# ------------------------------------------------------------------ the policy and the classes
def test_the_shipped_policy_holds():
    co.reset_for_tests()
    found = co.policy()
    assert found is not None and "truth" in found["kinds"][co.TRUTH] and "prompt" in found["kinds"][co.CONTROL]
    assert found["max_stream_frames"] >= 1 and found["max_priority_frames"] >= 1


@pytest.mark.parametrize("change", [
    {"control": "prompt"}, {"control": [""]}, {"truth": [3]}, {"truth": ["prompt"]},
    {"max_stream_frames": 0}, {"max_priority_frames": True}, {"max_stream_frames": "many"},
])
def test_an_outbound_policy_that_does_not_hold_is_said_once(held, caplog, change):
    held.update(change)
    with caplog.at_level("WARNING"):
        assert co.policy() is None and co.policy() is None
    assert len([r for r in caplog.records if "does not hold" in r.getMessage()]) == 1


@pytest.mark.parametrize("msg,kind", [
    ({"type": "markup", "addressed": True}, co.CONTROL), ({"type": "prompt"}, co.CONTROL),
    ({"type": "truth"}, co.TRUTH), ({"type": "markup", "addressed": False}, co.STREAM),
    ({"type": "telemetry"}, co.STREAM), ({}, co.STREAM),
])
def test_each_frame_has_its_class(held, msg, kind):
    assert co.frame_class(msg, co.policy()) == kind


def test_without_a_policy_every_frame_is_stream():
    assert co.frame_class({"type": "prompt", "addressed": True}, None) == co.STREAM


# ------------------------------------------------------------------ one cockpit's outbox
def test_replies_go_before_what_is_already_waiting(held):
    async def go():
        w = Writer(flowing=False, high=0)   # no room at all: everything queues
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        box.put(b"s1", co.STREAM)                                          # queued, then taken: blocks on drain
        box.start()
        await until(lambda: w.wrote == [b"s1"])
        box.put(b"s2", co.STREAM)
        box.put(b"t1", co.TRUTH)
        box.put(b"c1", co.CONTROL)
        pending = box.pending()
        w.flowing.set()
        await until(lambda: len(w.wrote) == 4)
        box.close()
        return w.wrote, pending
    wrote, pending = run(go())
    assert wrote == [b"s1", b"c1", b"t1", b"s2"] and pending == {co.CONTROL: 1, co.TRUTH: 1, co.STREAM: 1}


def test_a_slow_reader_loses_its_oldest_stream_frames_and_they_are_counted(held):
    async def go():
        w = Writer(flowing=False, high=0)   # no room at all: everything queues
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        for n in range(5):
            assert box.put(f"s{n}".encode(), co.STREAM)
        box.start()
        w.flowing.set()
        await until(lambda: len(w.wrote) == 3)
        box.close()
        return w.wrote, box.dropped
    wrote, dropped = run(go())
    assert wrote == [b"s2", b"s3", b"s4"] and dropped == 2


def test_a_reader_that_stopped_reading_its_replies_is_reported(held):
    w = Writer(flowing=False, high=0)   # no room at all: everything queues
    box = co.Outbox(w, co.policy(), on_fault=lambda: None)
    assert box.put(b"c1", co.CONTROL) and box.put(b"c2", co.CONTROL)
    assert box.put(b"c3", co.CONTROL) is False                            # past max_priority_frames
    assert box.put(b"t1", co.TRUTH) and box.put(b"t2", co.TRUTH) and box.put(b"t3", co.TRUTH) is False
    assert box.dropped == 0 and box.put(b"", co.CONTROL) is True          # nothing to send is no fault


def test_without_a_policy_nothing_is_bounded():
    w = Writer(flowing=False, high=0)   # no room at all: everything queues
    box = co.Outbox(w, None, on_fault=lambda: None)
    for n in range(50):
        assert box.put(b"x", co.CONTROL) and box.put(b"y", co.STREAM)
    assert box.dropped == 0 and box.pending() == {co.CONTROL: 50, co.TRUTH: 0, co.STREAM: 50}


def test_an_unknown_kind_is_stream(held):
    box = co.Outbox(Writer(flowing=False, high=0), co.policy(), on_fault=lambda: None)
    box.put(b"x", "loud")
    assert box.pending()[co.STREAM] == 1


def test_delivery_is_awaited_until_it_is_on_the_wire(held):
    async def go():
        w = Writer(flowing=False)
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        box.start()
        waiting = asyncio.ensure_future(box.deliver([b"h1", b"", b"h2", b"h3"], co.CONTROL))   # past the bound: kept
        await asyncio.sleep(0.05)
        early = waiting.done()
        w.flowing.set()
        delivered = await asyncio.wait_for(waiting, 2)
        box.close()
        return early, delivered, w.wrote
    early, delivered, wrote = run(go())
    assert early is False and delivered is True and wrote == [b"h1", b"h2", b"h3"]


def test_a_broken_socket_fails_the_delivery_and_lets_the_cockpit_go(held):
    async def go():
        w = Writer()
        faults: List[bool] = []
        box = co.Outbox(w, co.policy(), on_fault=lambda: faults.append(True))
        box.start()
        w.broken = True
        delivered = await asyncio.wait_for(box.deliver([b"h1"], co.CONTROL), 2)
        return delivered, faults
    assert run(go()) == (False, [True])


def test_closing_a_cockpit_answers_what_waits_on_it(held):
    async def go():
        w = Writer(flowing=False)
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        box.start()
        box.put(b"s1", co.STREAM)
        await until(lambda: w.wrote == [b"s1"])
        waiting = asyncio.ensure_future(box.deliver([b"h1"], co.CONTROL))
        await asyncio.sleep(0.02)
        box.close()
        return await asyncio.wait_for(waiting, 2)
    assert run(go()) is False


def test_a_fault_handler_that_fails_does_not_escape(held):
    async def go():
        w = Writer(flowing=False, high=0)
        box = co.Outbox(w, co.policy(), on_fault=lambda: (_ for _ in ()).throw(RuntimeError("x")))
        box.put(b"s1", co.STREAM)                                          # queued: the pump meets the fault
        w.broken = True
        w.flowing.set()
        box.start()
        await asyncio.sleep(0.05)
        return box._task.done() and box._task.exception() is None
    assert run(go()) is True


# ------------------------------------------------------------------ through the bridge
def bridge() -> Any:
    b = CockpitAttachBridge.__new__(CockpitAttachBridge)
    b._clients = set()
    b._outboxes = {}
    b._sessions = {}
    b._spoke = set()
    b._autonomy_holds = {}
    b.stats = {"dropped": 0, "addressed": 0}
    b._publish_presence = lambda: None
    return b


def attach(b, w) -> co.Outbox:
    box = co.Outbox(w, co.policy(), on_fault=lambda: b._drop(w))
    b._outboxes[w] = box
    box.start()
    b._clients.add(w)
    return box


def test_a_slow_cockpit_never_holds_up_a_fast_one_or_the_organism(held):
    async def go():
        b = bridge()
        fast, slow = Writer(), Writer(flowing=False)
        attach(b, fast)
        attach(b, slow)
        for n in range(10):
            b._broadcast({"type": "markup", "text": f"line {n}"})        # returns at once
        await until(lambda: len(fast.wrote) == 10)
        lost = b._outboxes[slow].dropped
        b._drop(slow)
        return len(fast.wrote), lost, b.stats
    fast_count, lost, stats = run(go())
    assert fast_count == 10 and lost >= 6 and stats["stream_dropped"] == lost


def test_a_reply_reaches_its_cockpit_ahead_of_queued_output(held):
    async def go():
        b = bridge()
        w = Writer(flowing=False)
        attach(b, w)
        b._sessions["s-1"] = w
        b._broadcast({"type": "markup", "text": "out 1"})
        await until(lambda: len(w.wrote) == 1)
        b._broadcast({"type": "markup", "text": "out 2"})
        from backend.core.ouroboros.battle_test.attach_session import session_scope
        with session_scope("s-1"):
            b._broadcast({"type": "markup", "text": "your answer"})
        w.flowing.set()
        await until(lambda: len(w.wrote) == 3)
        return [json.loads(x)["text"] for x in w.wrote]
    assert run(go()) == ["out 1", "your answer", "out 2"]


def test_a_cockpit_that_stopped_reading_its_replies_is_let_go(held):
    async def go():
        b = bridge()
        w = Writer(flowing=False)
        attach(b, w)
        for n in range(4):
            b._send(w, b"reply", co.CONTROL)
        return w in b._clients, w.closed, b.stats.get("stalled")
    present, closed, stalled = run(go())
    assert present is False and closed is True and stalled == 1


def test_before_its_outbox_exists_a_cockpit_is_written_directly_and_a_closed_one_dropped(held):
    b = bridge()
    w = Writer()
    b._clients.add(w)
    b._send(w, b"hydration", co.TRUTH)
    assert w.wrote == [b"hydration"]
    w.closed = True
    b._send(w, b"late", co.STREAM)
    assert w not in b._clients and w.wrote == [b"hydration"]


def test_a_write_fault_drops_the_cockpit(held):
    b = bridge()
    w = Writer()
    w.broken = True
    b._clients.add(w)
    b._send(w, b"x", co.STREAM)
    assert w not in b._clients


def test_a_retained_history_is_awaited_onto_the_wire(held):
    async def go():
        b = bridge()
        w = Writer(flowing=False)
        attach(b, w)
        waiting = asyncio.ensure_future(b._deliver(w, [b"h1", b"h2"]))
        await asyncio.sleep(0.05)
        early = waiting.done()
        w.flowing.set()
        return early, await asyncio.wait_for(waiting, 2), w.wrote
    early, delivered, wrote = run(go())
    assert early is False and delivered is True and wrote == [b"h1", b"h2"]


def test_before_its_outbox_a_history_is_written_and_drained_directly(held):
    async def go():
        b = bridge()
        w = Writer()
        return await b._deliver(w, [b"h1"]), w.wrote
    assert run(go()) == (True, [b"h1"])


def test_while_the_socket_keeps_up_a_burst_loses_nothing(held):
    """A burst written before the pump runs (a 40-line diff) goes straight
    through to a reader that keeps up: nothing queued, nothing dropped."""
    w = Writer(high=64)
    box = co.Outbox(w, co.policy(), on_fault=lambda: None)
    for n in range(10):
        box.put(f"s{n}".encode(), co.STREAM)
    assert len(w.wrote) == 10 and box.dropped == 0 and not any(box.pending().values())


def test_once_the_socket_is_full_frames_queue_and_order_returns(held):
    async def go():
        w = Writer(flowing=False, high=4)
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        box.start()
        box.put(b"s1", co.STREAM)
        box.put(b"s2", co.STREAM)                                          # 4 bytes unread: full now
        box.put(b"s3", co.STREAM)
        box.put(b"c1", co.CONTROL)
        queued = box.pending()
        w.flowing.set()
        await until(lambda: len(w.wrote) == 4)
        box.close()
        return queued, w.wrote
    queued, wrote = run(go())
    assert queued == {co.CONTROL: 1, co.TRUTH: 0, co.STREAM: 1} and wrote == [b"s1", b"s2", b"c1", b"s3"]


def test_a_writer_with_no_transport_to_ask_is_queued_not_lost(held):
    class Bare:
        wrote: List[bytes] = []

        def write(self, data):
            self.wrote.append(data)
    box = co.Outbox(Bare(), co.policy(), on_fault=lambda: None)
    box.put(b"x", co.STREAM)
    assert box.pending()[co.STREAM] == 1


def test_a_socket_that_fails_on_a_straight_through_write_lets_the_cockpit_go(held):
    async def go():
        b = bridge()
        w = Writer()
        attach(b, w)
        w.broken = True
        b._send(w, b"x", co.STREAM)
        return w in b._clients, w in b._outboxes
    assert run(go()) == (False, False)


def test_room_in_the_socket_never_lets_a_frame_overtake_one_already_waiting(held):
    async def go():
        w = Writer(flowing=False, high=4)
        box = co.Outbox(w, co.policy(), on_fault=lambda: None)
        box.put(b"s1", co.STREAM)
        box.put(b"s2", co.STREAM)                                          # full
        box.put(b"s3", co.STREAM)                                          # waits
        w.unread = 0                                                       # the reader took bytes; the pump has not run
        box.put(b"s4", co.STREAM)
        box.start()
        w.flowing.set()
        await until(lambda: len(w.wrote) == 4)
        box.close()
        return w.wrote
    assert run(go()) == [b"s1", b"s2", b"s3", b"s4"]


def test_an_abandoned_delivery_does_not_keep_a_broken_cockpit_from_being_let_go(held):
    async def go():
        w = Writer(flowing=False, high=0)
        faults: List[bool] = []
        box = co.Outbox(w, co.policy(), on_fault=lambda: faults.append(True))
        box.put(b"s1", co.STREAM)
        waiting = asyncio.ensure_future(box.deliver([b"h1"], co.CONTROL))
        await asyncio.sleep(0.01)
        waiting.cancel()                                                   # whoever waited went away
        box.start()
        await asyncio.sleep(0.01)
        w.broken = True
        w.flowing.set()
        await until(lambda: bool(faults))
        return faults
    assert run(go()) == [True]


def test_a_cockpit_that_attaches_over_a_real_socket_gets_an_outbox_and_loses_it_when_it_leaves():
    import shutil
    import tempfile
    from pathlib import Path
    from backend.core.ouroboros.battle_test.cockpit_attach import CockpitAttachClient
    folder = tempfile.mkdtemp(prefix="ovo", dir="/tmp")
    sock = Path(folder) / "a.sock"

    async def go():
        b = CockpitAttachBridge(path=sock, truth_provider=lambda: {}, truth_paths=lambda: [])
        assert await b.start()
        client = CockpitAttachClient(path=sock, on_hydration=lambda payload: None)
        assert await client.connect()
        attached = await until(lambda: len(b._outboxes) == 1)
        heard: List[Any] = []
        client._on_line = heard.append
        b._broadcast({"type": "line", "text": "through the outbox"})
        await client.close()
        left = await until(lambda: not b._outboxes)
        await b.stop()
        return attached, left
    try:
        assert run(go()) == (True, True)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
