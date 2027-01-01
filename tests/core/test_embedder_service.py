"""The embedder's process: one per folder, answers in its own space, and leaves when it should."""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import types
from pathlib import Path

import numpy as np
import pytest

from backend.core import daemon_link, policy_file, sovereign_state
from backend.core.embedder import policy as ep, service as sv, vectors
from backend.core.embedder.lanes import Interrupted
from backend.core.embedder.space import VectorSpace

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no local sockets with a peer check there")
ROOT = Path(__file__).resolve().parents[2]
SPACE = VectorSpace("tiny", 3, True, 512, "cls", "ab" * 32)


class Engine:
    """A text of n characters is (n, 1, 0). '!' runs until let go; '?' breaks, quoting the text."""
    space = SPACE

    def __init__(self):
        self.started, self.go, self.ran = threading.Event(), threading.Event(), []

    def encode(self, text):
        return types.SimpleNamespace(text=text, tokens=len(text))

    def stopper(self):
        asked = threading.Event()
        return types.SimpleNamespace(ask=asked.set, asked=asked)

    def run(self, batch, stop):
        texts = [e.text for e in batch]
        self.ran.extend(texts)
        if any(t.startswith("?") for t in texts):
            raise RuntimeError(f"could not read {texts}")
        if any(t.startswith("!") for t in texts):
            self.started.set()
            while not self.go.wait(0.002):
                if stop.asked.is_set():
                    raise Interrupted()
        return [np.array([e.tokens, 1, 0], np.float32) for e in batch]


class Limits_:
    def reconnect_base_s(self): return 0.01
    def reconnect_cap_s(self): return 0.02
    def handshake_timeout_s(self): return 5.0
    def heartbeat_s(self): return 60.0
    def max_frame_bytes(self): return 1 << 22


class Link(daemon_link.DaemonLink):
    protocol = sv.PROTOCOL


def _policy(**changed):
    base = ep.parse(dict(policy_file.section("embedder")))
    return dataclasses.replace(base, **{"how": {**base.how, "dim": 3}, "idle_unload_s": 60.0, **changed})


def _limits():
    return sv.Limits(**{n: getattr(_policy(), n) for n in sv.Limits.__dataclass_fields__})


@pytest.fixture
def folder():
    made = Path(tempfile.mkdtemp(prefix="em", dir="/tmp"))
    yield made
    shutil.rmtree(made, ignore_errors=True)


@pytest.fixture(autouse=True)
def calm(monkeypatch):
    """No verdict unless a test publishes one."""
    readings = []

    async def watch(_path, *, boot, s):
        for reading in readings:
            yield reading
        await asyncio.Event().wait()
    monkeypatch.setattr(sovereign_state, "watch", watch)
    return readings


class Client:
    def __init__(self, folder):
        self.said = asyncio.Queue()
        self.link = Link(Limits_(), path=folder / sv.SOCKET)
        self.link.on("*", self.said.put_nowait)
        self._ids = itertools.count(1)

    async def ask(self, texts, *, lane="interactive", space=SPACE.digest, **more):
        name = next(self._ids)
        await self.link.send({"type": "embed", "id": name, "space": space, "lane": lane, "texts": texts, **more})
        return name

    async def all_heard(self):
        """Everything sent so far was taken: a request that is refused at once is answered after them."""
        last = await self.ask([])
        while (await self.hear("refused")).payload["id"] != last:
            pass

    async def hear(self, kind=None):
        while True:
            frame = await asyncio.wait_for(self.said.get(), 10)
            if kind is None or frame.type == kind:
                return frame


@contextlib.asynccontextmanager
async def up(folder, engine, **changed):
    """(client, the task that serves), both ended after."""
    read, write = os.pipe()
    serving = asyncio.ensure_future(sv.serve(folder, engine, _policy(**changed), write))
    from backend.core.owned_process import announced
    assert await announced(read, 10)
    client = Client(folder)
    await client.link.start()
    assert await client.link.wait_connected(10)
    try:
        yield client, serving
    finally:
        engine.go.set()
        await client.link.close()
        serving.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await serving


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, 40))


def _table(frame):
    return vectors.unpack(frame.binary, digest=SPACE.digest, dim=3).tolist()


# -- answers ----------------------------------------------------------------

def test_it_names_its_space_and_answers_in_the_order_asked(folder):
    async def go():
        async with up(folder, Engine()) as (client, _):
            assert VectorSpace(**(await client.hear("space")).payload["space"]) == SPACE
            name = await client.ask(["ab", "abcd", "a"])
            found = await client.hear("vectors")
            assert found.payload["id"] == name and _table(found) == [[2, 1, 0], [4, 1, 0], [1, 1, 0]]
    _run(go())


@pytest.mark.parametrize("how, why", [
    (dict(texts=["a"], space="00" * 32), "another space"), (dict(texts=["a"], lane="fast"), "no such lane"),
    (dict(texts=["a"], lane=["interactive"]), "no such lane"), (dict(texts=[]), "list of texts"),
    (dict(texts="abc"), "list of texts"), (dict(texts=["a", 3]), "list of texts"),
])
def test_a_request_that_cannot_be_answered_is_refused_and_the_next_one_is_not(folder, how, why):
    async def go():
        engine = Engine()
        async with up(folder, engine) as (client, _):
            name = await client.ask(**how)
            refused = await client.hear("refused")
            assert refused.payload["id"] == name and why in refused.payload["why"] and not engine.ran
            await client.ask(["ok"])
            assert _table(await client.hear("vectors")) == [[2, 1, 0]]
    _run(go())


def test_a_request_whose_answer_would_not_fit_a_frame_is_refused(folder):
    limit = sv._REPLY_ROOM + 12 * 5
    assert sv.most_texts(_policy(max_frame_bytes=limit)) == 5
    assert sv.most_texts(_policy(max_frame_bytes=limit - 1)) == 4

    async def go():
        async with up(folder, Engine(), max_frame_bytes=limit) as (client, _):
            await client.ask(["a"] * 6)
            assert "at most 5" in (await client.hear("refused")).payload["why"]
            await client.ask(["a"] * 5)
            assert len(_table(await client.hear("vectors"))) == 5
    _run(go())


def test_what_the_model_says_when_it_breaks_is_not_repeated(folder):
    async def go():
        async with up(folder, Engine()) as (client, _):
            await client.ask(["?secret"])
            assert (await client.hear("refused")).payload["why"] == "RuntimeError"
    _run(go())


@pytest.mark.parametrize("name", [None, "1", 1])
def test_a_request_without_a_number_of_its_own_ends_the_connection(folder, name):
    async def go():
        engine = Engine()
        async with up(folder, engine) as (client, _):
            await client.ask(["!"])
            await asyncio.to_thread(engine.started.wait, 10)
            await client.link.send({"type": "embed", "id": name, "space": SPACE.digest, "lane": "interactive",
                                    "texts": ["x"]})
            await client.hear("link_down")
    _run(go())


def test_what_is_taken_back_is_not_computed(folder):
    async def go():
        engine = Engine()
        async with up(folder, engine) as (client, _):
            await client.ask(["!"], lane="background")
            await asyncio.to_thread(engine.started.wait, 10)
            name = await client.ask(["never"], lane="background")
            await client.link.send({"type": "forget", "id": name})
            await client.link.send({"type": "forget", "id": 99})
            last = await client.ask(["after"], lane="background")
            await client.all_heard()
            engine.go.set()
            while (await client.hear("vectors")).payload["id"] != last:
                pass
            assert "never" not in engine.ran
    _run(go())


def test_a_client_that_goes_takes_its_requests_with_it(folder):
    async def go():
        engine = Engine()
        async with up(folder, engine) as (client, _):
            other = Client(folder)
            await other.link.start()
            assert await other.link.wait_connected(10)
            await client.ask(["!"], lane="background")
            await asyncio.to_thread(engine.started.wait, 10)
            await other.ask(["gone"], lane="background")
            await other.link.close()
            await client.ask(["kept"], lane="background")
            engine.go.set()
            await client.hear("vectors")
            assert _table(await client.hear("vectors")) == [[4, 1, 0]] and "gone" not in engine.ran
    _run(go())


# -- how long it stays --------------------------------------------------------

def test_it_ends_when_nothing_was_asked_for_long_enough(folder):
    async def go():
        async with up(folder, Engine(), idle_unload_s=0.3) as (client, serving):
            assert await asyncio.wait_for(serving, 10) == "idle"
            assert not (folder / sv.SOCKET).exists()
    _run(go())


def test_work_in_hand_is_not_idleness_and_the_wait_starts_over_after_it(folder):
    async def go():
        engine, loop = Engine(), asyncio.get_running_loop()
        async with up(folder, engine, idle_unload_s=0.4) as (client, serving):
            await client.ask(["!"])
            await client.ask(["quick"], lane="background")
            await client.all_heard()        # one that is over beside one that runs is no rest either
            done, _ = await asyncio.wait({serving}, timeout=1.0)
            assert not done
            engine.go.set()
            await client.hear("vectors")
            await client.hear("vectors")
            answered = loop.time()
            assert await asyncio.wait_for(serving, 10) == "idle"
            assert loop.time() - answered >= 0.3
    _run(go())


def test_it_waits_as_long_as_the_policy_says_and_the_first_reason_stands():
    async def go():
        loop = asyncio.get_running_loop()
        service = sv.Service(None, SPACE, _policy(idle_unload_s=50.0), b"")
        assert 49 < service._timer.when() - loop.time() <= 50
        service.end("first")
        service.end("second")
        assert await service.over() == "first"
        service._timer.cancel()
    _run(go())


def test_it_does_not_leave_before_the_last_answer_is_out():
    async def go():
        sending, let, sent = asyncio.Event(), asyncio.Event(), []

        async def send(payload, _binary):
            sending.set()
            await let.wait()
            sent.append(payload["type"])
        service = sv.Service(sv.Lanes(Engine(), _limits()), SPACE, _policy(), b"")
        ask = {"id": 1, "space": SPACE.digest, "lane": "interactive", "texts": ["a"]}
        service._take(types.SimpleNamespace(send=send), types.SimpleNamespace(type="embed", payload=ask), {})
        await sending.wait()
        closing = asyncio.ensure_future(service.close())
        asyncio.get_running_loop().call_later(0.05, let.set)
        await closing
        assert sent == ["vectors"]
    _run(go())


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT])
def test_told_to_stop_it_finishes_and_tidies_up(folder, sig):
    async def go():
        engine = Engine()
        async with up(folder, engine) as (client, serving):
            await client.ask(["!in hand"])
            await asyncio.to_thread(engine.started.wait, 10)
            os.kill(os.getpid(), sig)
            engine.go.set()
            await client.hear("vectors")
            assert await asyncio.wait_for(serving, 10) == "told to" and not (folder / sv.SOCKET).exists()
    before = signal.signal(sig, lambda *_: None)        # without a handler of its own, nothing ends
    try:
        _run(go())
    finally:
        signal.signal(sig, before)


def _reading(tier):
    state = None if tier is None else types.SimpleNamespace(pressure_tier=tier)
    return types.SimpleNamespace(state=state)


@pytest.mark.parametrize("tier", ["HIGH", "CRITICAL"])
def test_memory_ends_it_after_the_batch_in_hand(folder, calm, tier):
    async def go():
        engine, release = Engine(), asyncio.Event()

        async def watch(_path, *, boot, s):
            for calm_one in (None, s.calm_tier, "ELEVATED"):
                yield _reading(calm_one)
            await release.wait()
            yield _reading(tier)
        sovereign_state.watch = watch
        async with up(folder, engine) as (client, serving):
            running = await client.ask(["!in hand"])
            await asyncio.to_thread(engine.started.wait, 10)
            waiting = await client.ask(["waits"])
            await client.all_heard()
            release.set()
            refused = await client.hear("refused")
            assert (refused.payload["id"], refused.payload["why"]) == (waiting, "Closed") and not serving.done()
            engine.go.set()
            assert (await client.hear("vectors")).payload["id"] == running
            assert tier in await asyncio.wait_for(serving, 10)
    keep = sovereign_state.watch
    try:
        _run(go())
    finally:
        sovereign_state.watch = keep


def test_a_verdict_that_cannot_be_followed_is_said_and_ends_nothing(folder, monkeypatch, caplog):
    def broken(*_a, **_k):
        raise ValueError("no tier")
    monkeypatch.setattr(sovereign_state, "act_at", broken)

    async def go():
        async with up(folder, Engine()) as (client, serving):
            await client.ask(["ok"])
            await client.hear("vectors")
            assert not serving.done()
    _run(go())
    assert any("memory is not watched" in r.getMessage() for r in caplog.records)


# -- one per folder -------------------------------------------------------------

def test_the_lock_is_one_process_s_and_goes_with_it(folder):
    take = "import sys, pathlib; from backend.core.embedder import service as s; " \
           "print(s.hold(pathlib.Path(sys.argv[1])) is not None, flush=True); sys.stdin.read()"
    first = subprocess.Popen([sys.executable, "-c", take, str(folder)], cwd=ROOT, text=True,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert first.stdout.readline().strip() == "True"
        assert sv.hold(folder) is None
        first.kill()
        first.wait()
        held = sv.hold(folder)
        assert held is not None
        os.close(held)
        assert (folder / sv.LOCK).stat().st_mode & 0o777 == 0o600
    finally:
        first.kill()
        first.communicate()


def test_a_second_one_leaves_before_it_loads_a_model(folder, monkeypatch):
    held = sv.hold(folder)
    try:
        assert sv.main(["--dir", str(folder), "--model", str(folder / "nothing here")]) == sv.TAKEN
        assert not (folder / sv.KEY).exists()
    finally:
        os.close(held)


def test_no_policy_is_no_embedder(folder, monkeypatch):
    monkeypatch.setattr(sv, "current", lambda: None)
    assert sv.main(["--dir", str(folder), "--model", str(folder)]) == sv.SWITCHED_OFF
    assert not (folder / sv.LOCK).exists()


def test_each_life_has_its_own_key_for_this_user_only(folder):
    (folder / (sv.KEY + ".new")).write_text("left by a crash")
    first, second = sv.new_key(folder), sv.new_key(folder)
    assert first != second and daemon_link.load_key(folder / sv.KEY) == second
    assert (folder / sv.KEY).stat().st_mode & 0o777 == 0o600 and sorted(p.name for p in folder.iterdir()) == [sv.KEY]
