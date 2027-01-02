"""The client against real embedder processes, with a stand-in for the model."""
from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import numpy as np
import psutil
import pytest

from backend.core import policy_file, sovereign_state
from backend.core.embedder import client as cl, policy as ep, service as sv
from backend.core.embedder.space import SpaceUnavailable
from backend.core.state_dirs import StateDirError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no local sockets with a peer check there")
ROOT = Path(__file__).resolve().parents[2]

#: service.main with a model whose vector for a text of n characters is (n, its pid, 0).
#: "slow" takes 1 s; "die" ends the process. Each start and each text computed is written down.
STUB = """
import os, sys, time, types
import numpy as np
from backend.core.embedder import service, policy
from backend.core.embedder.space import VectorSpace
folder = sys.argv[sys.argv.index("--dir") + 1]
def note(word):
    with open(folder + "/notes", "a") as f: f.write(word + "\\n")
class Engine:
    space = VectorSpace("tiny", 3, True, 512, "cls", "ab" * 32)
    def __init__(self, model, how): note("start"); time.sleep(float(os.environ.get("STUB_LOAD_S", "0")))
    def encode(self, text): return types.SimpleNamespace(text=text, tokens=len(text))
    def stopper(self): return types.SimpleNamespace(ask=lambda: None)
    def run(self, batch, stop):
        for e in batch:
            note(e.text)
            if e.text == "slow": time.sleep(1)
            if e.text == "die": os._exit(9)
        return [np.array([e.tokens, os.getpid(), 0], np.float32) for e in batch]
fake = types.ModuleType("backend.core.embedder.onnx_engine"); fake.OnnxEngine = Engine
sys.modules[fake.__name__] = fake
import dataclasses
real = policy.current()
service.current = lambda: dataclasses.replace(real, how={**real.how, "dim": 3},
                                              idle_unload_s=float(os.environ.get("STUB_IDLE_S", "60")))
async def nothing(shed): pass
service.follow_memory = nothing
sys.exit(service.main())
"""


class Client(cl.Client):
    @staticmethod
    def _program():
        return [sys.executable, "-c", STUB]


async def _yes():
    return True, "fits"


def _policy(**changed):
    base = ep.parse(dict(policy_file.section("embedder")))
    how = {"how": {**base.how, "dim": 3}, "timeout_ms": {"interactive": 15000.0, "background": 15000.0},
           "start_timeout_s": 15.0, "restart": {"base_s": 0.01, "cap_s": 0.02, "limit": 5, "window_s": 300.0}}
    return dataclasses.replace(base, **{**how, **changed})


@pytest.fixture
def folder():
    made = Path(tempfile.mkdtemp(prefix="ec", dir="/tmp"))
    yield made
    for proc in _serving(made):
        proc.kill()
    shutil.rmtree(made, ignore_errors=True)


def _serving(folder):
    found = []
    for proc in psutil.process_iter(["cmdline"]):
        line = proc.info["cmdline"] or []
        if str(folder) in line and STUB in line and cl._HELPER not in line:
            found.append(proc)
    return found


@pytest.fixture
def make(folder):
    made = []

    def build(*, owner=None, admit=_yes, where=None, model=lambda: folder, **changed):
        where = where or (lambda: (folder, owner or os.getpid()))
        made.append(Client(_policy(**changed), where=where, model=model, admit=admit))
        return made[-1]
    yield build
    for client in made:
        client.close()


def _notes(folder):
    return (folder / "notes").read_text().split() if (folder / "notes").exists() else []


def _until(true, limit_s=10.0):
    end = time.monotonic() + limit_s
    while not true():
        assert time.monotonic() < end, "it did not come about"
        time.sleep(0.01)


def _ended(pid):
    return not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_it_starts_one_answers_in_order_and_ends_what_it_owns(folder, make):
    client = make()
    found = client.embed(["ab", "a", "ab", "abcd"], "interactive")
    assert found[:, 0].tolist() == [2, 1, 2, 4] and found.dtype == np.float32
    pid = int(found[0, 1])
    assert [p.pid for p in _serving(folder)] == [pid] and pid != os.getpid()
    client.close()
    assert _ended(pid) and _notes(folder).count("start") == 1


def test_who_waits_when_it_is_closed_is_told_and_it_can_be_used_again(folder, make):
    client = make()
    client.embed(["up"], "interactive")

    async def on_a_loop():
        with pytest.raises(cl.Unavailable, match="let go of"):
            await client.embed_async(["slow", "b"], "background")
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        waits, loops = pool.submit(client.embed, ["slow"], "background"), pool.submit(asyncio.run, on_a_loop())
        _until(lambda: "slow" in _notes(folder))
        _until(lambda: len(client._asked) == 2)
        client.close()
        client.close()
        with pytest.raises(cl.Unavailable, match="let go of"):
            waits.result(10)
        loops.result(10)
    assert client.embed(["again"], "interactive")[0, 0] == 5

    async def gives_up():
        asked = asyncio.ensure_future(client._within(["slow"], "background"))
        while "slow" not in _notes(folder)[-1:]:
            await asyncio.sleep(0.01)
        asked.cancel()
        with pytest.raises(asyncio.CancelledError):     # its caller's own doing, not a close
            await asked
    client._put(gives_up()).result(10)


def test_a_text_seen_before_needs_no_process(folder, make):
    client = make()
    first = client.embed(["seen", "twice"], "background")
    _serving(folder)[0].kill()
    assert (client.embed(["twice", "seen"], "interactive") == first[::-1]).all()
    assert _notes(folder) == ["start", "seen", "twice"]


def test_nothing_asked_is_an_empty_table_and_starts_nothing(folder, make):
    assert make().embed([], "interactive").shape == (0, 3) and _notes(folder) == []


def test_many_threads_and_a_loop_share_one_start(folder, make, monkeypatch):
    client, starts, real = make(), [], cl.Client._start

    async def counted(self):
        starts.append(1)
        return await real(self)
    monkeypatch.setattr(cl.Client, "_start", counted)

    async def on_a_loop():
        return await asyncio.gather(*(client.embed_async(["l" * n], "interactive") for n in range(1, 6)))
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        asked = [pool.submit(client.embed, ["t" * n], "background") for n in range(1, 9)]
        looped = asyncio.run(on_a_loop())
    assert [f.result()[0, 0] for f in asked] == list(range(1, 9))
    assert [r[0, 0] for r in looped] == list(range(1, 6)) and _notes(folder).count("start") == 1
    assert len(starts) == 1


def test_two_processes_starting_at_once_end_up_with_one(folder, make):
    one, two = make(), make()
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(lambda c: c.embed(["x"], "interactive"), (one, two)))
    assert rows[0][0, 1] == rows[1][0, 1] and _notes(folder).count("start") == 1 and len(_serving(folder)) == 1


def test_a_late_start_costs_its_caller_the_timeout_and_serves_the_next(folder, make, monkeypatch):
    monkeypatch.setenv("STUB_LOAD_S", "1.5")
    client = make(timeout_ms={"interactive": 200.0, "background": 15000.0})
    began = time.monotonic()
    with pytest.raises(cl.Unavailable, match="within 200 ms"):
        client.embed(["voice"], "interactive")
    assert time.monotonic() - began < 1.0
    assert client.embed(["after"], "background")[0, 0] == 5 and _notes(folder).count("start") == 1


def test_prewarm_returns_at_once_and_the_first_request_finds_it_up(folder, make):
    client = make()
    client.prewarm()
    client.prewarm()
    _until(lambda: client._link is not None)
    pid = _serving(folder)[0].pid
    assert client.embed(["x"], "interactive")[0, 1] == pid and _notes(folder).count("start") == 1


def test_a_prewarm_that_fails_is_said_and_harms_nobody(folder, make, caplog):
    async def no():
        return False, "memory is HIGH"
    client = make(admit=no)
    with caplog.at_level("INFO", logger="JARVIS.Embedder"):
        client.prewarm()
        _until(lambda: any("memory is HIGH" in r.getMessage() for r in caplog.records))
    with pytest.raises(cl.Unavailable, match="memory is HIGH"):
        client.embed(["x"], "interactive")
    assert _notes(folder) == []


def test_what_is_given_up_is_taken_back(folder, make):
    client = make(timeout_ms={"interactive": 300.0, "background": 15000.0})
    client.embed(["up"], "background")
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        slow = pool.submit(client.embed, ["slow"], "background")
        _until(lambda: "slow" in _notes(folder))
        with pytest.raises(cl.Unavailable):
            client.embed(["given-up"], "interactive")
        slow.result()
    client.embed(["last"], "background")
    assert "given-up" not in _notes(folder)


def test_one_that_left_idle_is_started_again_for_the_next_request(folder, make, monkeypatch):
    monkeypatch.setenv("STUB_IDLE_S", "0.3")
    client = make()
    first = client.embed(["a"], "interactive")[0, 1]
    _until(lambda: _ended(int(first)))
    second = client.embed(["b"], "interactive")[0, 1]
    assert second != first and _notes(folder).count("start") == 2


def test_one_already_serving_is_used_whatever_memory_says(folder, make):
    async def no():
        return False, "memory is HIGH"
    first = make().embed(["x"], "interactive")
    assert make(admit=no).embed(["x"], "interactive")[0, 1] == first[0, 1]


@pytest.mark.parametrize("why, heard", [("Closed", cl._Gone), ("RuntimeError", cl.Unavailable)])
def test_one_that_is_closing_is_asked_again_elsewhere_and_a_refusal_is_final(make, why, heard):
    async def go():
        client = make()
        waiting = client._asked[1] = asyncio.get_running_loop().create_future()
        client._heard(types.SimpleNamespace(type="refused", payload={"id": 1, "why": why}))
        assert type(waiting.exception()) is heard
    asyncio.run(go())


def test_nobody_calls_after_one_that_left(folder, make, monkeypatch):
    monkeypatch.setenv("STUB_IDLE_S", "0.2")
    client = make()
    client.embed(["a"], "interactive")
    link = client._link
    _until(lambda: client._link is None)
    _until(lambda: link._task is None)
    assert _notes(folder).count("start") == 1


def test_one_that_dies_on_a_request_is_asked_once_more_and_then_given_up(folder, make):
    client = make()
    with pytest.raises(cl.Unavailable, match="left while it was asked"):
        client.embed(["die"], "interactive")
    assert _notes(folder) == ["start", "die", "start", "die"]
    assert client.embed(["fine"], "interactive")[0, 0] == 4


def test_a_crash_s_leftovers_do_not_hold_the_next_start(folder, make):
    client = make(handshake_timeout_s=8.0)
    pid = int(client.embed(["a"], "interactive")[0, 1])
    os.kill(pid, signal.SIGKILL)
    _until(lambda: client._link is None)
    assert (folder / sv.SOCKET).exists()
    began = time.monotonic()
    assert client.embed(["b"], "interactive")[0, 1] != pid
    assert time.monotonic() - began < 6.0


def test_one_that_keeps_dying_is_left_alone(folder, make):
    client = make(restart={"base_s": 0.01, "cap_s": 0.02, "limit": 2, "window_s": 300.0})
    with pytest.raises(cl.Unavailable):
        client.embed(["die"], "interactive")
    with pytest.raises(cl.Unavailable, match="crash loop"):
        client.embed(["x"], "interactive")
    assert _notes(folder).count("start") == 2


def test_one_that_cannot_be_started_says_so(folder, make, monkeypatch):
    client = make()
    monkeypatch.setattr(type(client), "_program", staticmethod(lambda: ["/nowhere/python"]))
    with pytest.raises(cl.Unavailable, match="could not be started"):
        client.embed(["x"], "interactive")


def test_a_folder_that_cannot_be_made_private_is_unavailable(folder, make, monkeypatch):
    def refuses(path):
        raise StateDirError(f"{path} is not yours")
    monkeypatch.setattr(cl, "private_dir", refuses)
    with pytest.raises(cl.Unavailable, match="is not yours"):
        make().embed(["x"], "interactive")


def test_more_texts_than_one_request_holds_are_sent_in_parts(folder, make):
    client = make(max_frame_bytes=4096)
    most = sv.most_texts(client._policy)
    texts = [f"{'t' * (n % 50)}{n}" for n in range(most * 2 + 1)]
    found = client.embed(texts, "background")
    assert found[:, 0].tolist() == [len(t) for t in texts]


# -- which space they are in --------------------------------------------------------

def test_the_vectors_come_with_the_space_they_were_made_in(folder, make):
    client = make()
    rows, space = client.embed_named(["ab", "a"], "interactive")
    assert rows[:, 0].tolist() == [2, 1] and (space.model_id, space.digest) == ("tiny", client._space.digest)

    async def on_a_loop():
        return await client.embed_named_async(["abc", "ab"], "background")
    rows, again = asyncio.run(on_a_loop())
    assert rows[:, 0].tolist() == [3, 2] and again == space


def test_nothing_asked_is_in_no_space(folder, make):
    rows, space = make().embed_named([], "interactive")
    assert rows.shape == (0, 3) and space is None and _notes(folder) == []


def test_a_space_that_changes_while_it_answers_is_not_put_on_the_vectors(folder, make):
    client = make()
    client.embed(["up"], "interactive")
    made_in, real = client._space, client._ask

    async def then_another(texts, lane, space):
        rows = await real(texts, lane, space)
        client._space = dataclasses.replace(space, weights_digest="cd" * 32)
        return rows
    client._ask = then_another
    _, space = client.embed_named(["x"], "interactive")
    assert space == made_in != client._space


# -- where it is --------------------------------------------------------------------

def test_where_and_which_model_are_found_off_the_callers_thread_at_each_start(folder, make):
    asked, folders = [], iter(["one", "two"])

    def where():
        asked.append(threading.current_thread())
        return folder / next(folders), os.getpid()

    def model():
        asked.append(threading.current_thread())
        return folder
    client = make(where=where, model=model)
    assert asked == []
    first = int(client.embed(["a"], "interactive")[0, 1])
    client.embed(["b"], "interactive")
    assert len(asked) == 2 and threading.current_thread() not in asked
    os.kill(first, signal.SIGKILL)
    _until(lambda: client._link is None)
    assert client.embed(["c"], "interactive")[0, 1] != first and len(asked) == 4
    assert _notes(folder / "one") == ["start", "a", "b"] and _notes(folder / "two") == ["start", "c"]


def test_the_link_answers_others_while_the_place_is_looked_for(folder, make):
    held = threading.Event()

    def where():
        held.wait(10)
        return folder, os.getpid()
    client = make(where=where)
    client.prewarm()
    try:
        assert client._put(client._within([], "interactive")).result(2)[0].shape == (0, 3)
    finally:
        held.set()


def test_one_already_serving_needs_no_model_on_disk(folder, make):
    def none():
        raise SpaceUnavailable("no model here")
    first = make().embed(["x"], "interactive")
    assert make(model=none).embed(["x"], "interactive")[0, 1] == first[0, 1]


@pytest.mark.parametrize("error", [SpaceUnavailable("gone"), OSError("gone"), StateDirError("gone")])
@pytest.mark.parametrize("which", ["where", "model"])
def test_a_place_or_model_that_cannot_be_had_is_unavailable_and_starts_nothing(folder, make, which, error):
    def fails():
        raise error
    with pytest.raises(cl.Unavailable, match="gone"):
        make(**{which: fails}).embed(["x"], "interactive")
    assert _notes(folder) == [] and _serving(folder) == []


# -- whose it is ------------------------------------------------------------------

def test_started_for_another_it_is_that_ones_to_end_and_nobody_s_child(folder, make):
    owner = subprocess.Popen(["/bin/sleep", "60"])
    try:
        client = make(owner=owner.pid)
        pid = int(client.embed(["x"], "interactive")[0, 1])
        mine = {c.pid for c in psutil.Process().children(recursive=True)}
        assert pid not in mine and os.getsid(pid) == pid        # nor of the helper's group, which may be ended whole
        client.close()
        assert not _ended(pid)
        owner.kill()
        owner.wait()
        _until(lambda: _ended(pid))
    finally:
        owner.kill()
        owner.wait()


@pytest.mark.parametrize("tier, goes", [(None, True), ("NORMAL", True), ("ELEVATED", True), ("HIGH", False),
                                        ("CRITICAL", False)])
def test_it_is_not_started_from_the_tier_on_at_which_it_would_leave(monkeypatch, tier, goes):
    calm = sovereign_state.settings().calm_tier
    named = calm if tier == "NORMAL" else tier
    monkeypatch.setattr(sovereign_state, "fresh_tier", lambda: (named, f"memory verdict {named}"))
    assert asyncio.run(cl.room_for_it()) == (goes, f"memory verdict {named}")
