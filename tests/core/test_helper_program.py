"""A small helper program and the link to it, against real processes."""
from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import json
import logging
import os
import shutil
import signal
import socket
import stat
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import psutil
import pytest

from backend.core import helper_link as hl, helper_program as hp, sovereign_state
from backend.core.state_dirs import StateDirError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no local sockets with a peer check there")
TERMS = hp.Terms("test-helper/1", "oracle", 60.0, 5.0, 2.0, 65536)
LINK = {"reconnect_base_s": 0.01, "reconnect_cap_s": 0.05, "heartbeat_s": 30.0}
RESTART = {"base_s": 0.01, "cap_s": 0.02, "limit": 5, "window_s": 300.0}
LIMIT_S = 20.0

#: Answers {"do": ...} with its pid. Each start and each request is written down in the folder.
PROGRAM = """
import asyncio, json, os, sys, time
from pathlib import Path
from backend.core import helper_program as hp
folder, terms, idle = Path(sys.argv[1]), hp.Terms(*json.loads(sys.argv[2])), float(os.environ.get("HELPER_IDLE_S", "60"))
def note(word):
    with open(folder / "notes", "a") as f: f.write(word + "\\n")
if hp.hold(folder) is None: note("taken"); sys.exit(hp.TAKEN)
from brainstem import parent_watch
parent_watch.install()
class Service:
    hello = {"made": "here"}
    async def answer(self, wanted):
        do = wanted["do"]; note(do)
        if do == "slow": await asyncio.sleep(0.6)
        if do == "long":
            try: await asyncio.sleep(60)
            except asyncio.CancelledError: note("taken back"); raise
        if do == "die": os._exit(9)
        if do == "unfit": raise hp.Unfit("not like that")
        if do == "break": raise KeyError("a secret")
        return {"pid": os.getpid(), "did": do}
    async def close(self): note("closed")
async def quiet(judge, shed): note("judge " + judge)
if os.environ.get("HELPER_MEMORY") != "real": hp.follow_memory = quiet
note("start")
import dataclasses
note("over: " + asyncio.run(hp.serve(folder, dataclasses.replace(terms, idle_unload_s=idle), lambda stay: Service(),
                                     int(sys.argv[sys.argv.index("--ready-fd") + 1]))))
"""


async def _yes():
    return True, "fits"


@pytest.fixture
def folder():
    made = Path(tempfile.mkdtemp(prefix="hp", dir="/tmp"))
    yield made
    for proc in _running(made):
        proc.kill()
    shutil.rmtree(made, ignore_errors=True)


def _running(folder):
    return [p for p in psutil.process_iter(["cmdline"]) if str(folder) in (p.info["cmdline"] or [])]


@pytest.fixture
def make(folder):
    made = []

    def build(*, where=None, admit=_yes, restart=RESTART, start_timeout_s=15.0, **terms):
        agreed = dataclasses.replace(TERMS, **terms)
        command = [sys.executable, "-c", PROGRAM, str(folder), json.dumps(dataclasses.astuple(agreed))]
        made.append(hl.Helper(hl.Pace(LINK, restart, start_timeout_s, agreed), where=where or (lambda: (folder, command)),
                              admit=admit))
        return made[-1]
    yield build
    for helper in made:
        helper.close()


def _notes(folder):
    return (folder / "notes").read_text().splitlines() if (folder / "notes").exists() else []


def _until(true, limit_s=10.0):
    end = time.monotonic() + limit_s
    while not true():
        assert time.monotonic() < end, "it did not come about"
        time.sleep(0.01)


def test_it_is_started_when_asked_and_ended_by_who_started_it(folder, make):
    helper = make()
    found = helper.ask({"do": "this"}, LIMIT_S)
    assert found["did"] == "this" and found["type"] == "answer"
    assert helper.ask({"do": "that"}, LIMIT_S)["pid"] == found["pid"]
    helper.close()
    assert not psutil.pid_exists(found["pid"]) and not (folder / hp.SOCKET).exists()
    assert _notes(folder) == ["start", "judge oracle", "this", "that", "closed", "over: told to"]
    assert helper.ask({"do": "again"}, LIMIT_S)["pid"] != found["pid"], "and it can be used again"


def test_its_folder_and_key_are_this_users_only(folder, make):
    make().ask({"do": "this"}, LIMIT_S)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700 and stat.S_IMODE((folder / hp.KEY).stat().st_mode) == 0o600


def test_a_refusal_is_told_in_words_and_a_failure_only_by_its_kind(make):
    helper = make()
    with pytest.raises(hl.Unavailable, match="refused: not like that"):
        helper.ask({"do": "unfit"}, LIMIT_S)
    with pytest.raises(hl.Unavailable) as said:
        helper.ask({"do": "break"}, LIMIT_S)
    assert str(said.value) == "refused: KeyError"
    assert helper.ask({"do": "this"}, LIMIT_S)["did"] == "this"


def test_threads_and_a_loop_share_one_start(folder, make):
    helper = make()

    async def both():
        return await asyncio.gather(*(helper.ask_async({"do": "a"}, LIMIT_S) for _ in range(3)))
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        asked = [pool.submit(helper.ask, {"do": "b"}, LIMIT_S) for _ in range(4)]
        pids = {found["pid"] for found in asyncio.run(both())} | {one.result()["pid"] for one in asked}
    assert len(pids) == 1 and _notes(folder).count("start") == 1


def test_two_who_start_one_at_once_end_up_with_the_same(folder, make):
    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        asked = [pool.submit(make().ask, {"do": "a"}, LIMIT_S) for _ in range(2)]
        assert len({one.result()["pid"] for one in asked}) == 1
    assert _notes(folder).count("start") == 1


def test_who_does_not_wait_has_its_request_taken_back(folder, make):
    helper = make()
    helper.ask({"do": "this"}, LIMIT_S)
    with pytest.raises(hl.Unavailable, match="no answer within 200 ms"):
        helper.ask({"do": "long"}, 0.2)
    _until(lambda: "taken back" in _notes(folder))


def test_who_waits_when_it_is_closed_is_told(folder, make):
    helper = make()
    helper.ask({"do": "this"}, LIMIT_S)
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        waits = pool.submit(helper.ask, {"do": "long"}, LIMIT_S)
        _until(lambda: "long" in _notes(folder))
        helper.close()
        with pytest.raises(hl.Unavailable, match="let go of"):
            waits.result()


def test_idle_it_leaves_and_the_next_request_has_a_new_one(folder, make, monkeypatch):
    monkeypatch.setenv("HELPER_IDLE_S", "0.3")
    helper = make()
    first = helper.ask({"do": "slow"}, LIMIT_S)["pid"]      # 0.6 s of work is not idleness
    _until(lambda: "over: idle" in _notes(folder))
    _until(lambda: not (folder / hp.SOCKET).exists())
    monkeypatch.setenv("HELPER_IDLE_S", "60")
    assert helper.ask({"do": "this"}, LIMIT_S)["pid"] != first


def test_told_to_leave_it_finishes_what_is_in_hand(folder, make):
    helper = make()
    pid = helper.ask({"do": "this"}, LIMIT_S)["pid"]
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        waits = pool.submit(helper.ask, {"do": "slow"}, LIMIT_S)
        _until(lambda: "slow" in _notes(folder))
        os.kill(pid, signal.SIGTERM)
        assert waits.result()["pid"] == pid
    _until(lambda: _notes(folder)[-1] == "over: told to")


def test_one_that_dies_on_a_request_is_asked_once_more_and_then_given_up(folder, make):
    helper = make()
    with pytest.raises(hl.Unavailable, match="it left while it was asked"):
        helper.ask({"do": "die"}, LIMIT_S)
    assert _notes(folder).count("die") == 2
    assert helper.ask({"do": "this"}, LIMIT_S)["did"] == "this", "a crash's leftovers hold up nobody"


def test_one_that_keeps_dying_is_left_alone(folder, make):
    helper = make(restart={**RESTART, "limit": 2})
    for _ in range(3):
        with pytest.raises(hl.Unavailable):
            helper.ask({"do": "die"}, LIMIT_S)
    assert _notes(folder).count("start") <= 3
    with pytest.raises(hl.Unavailable, match="not started"):
        helper.ask({"do": "this"}, LIMIT_S)


def test_it_ends_with_the_process_it_belongs_to(folder):
    starter = ("import sys, json, time\nfrom pathlib import Path\nfrom backend.core import helper_link as hl, helper_program as hp\n"
               "async def yes(): return True, ''\n"
               "p, f, link, restart, terms = sys.argv[1], sys.argv[2], *map(json.loads, sys.argv[3:])\n"
               "h = hl.Helper(hl.Pace(link, restart, 15.0, hp.Terms(*terms)), admit=yes,\n"
               "              where=lambda: (Path(f), [sys.executable, '-c', p, f, json.dumps(terms)]))\n"
               "print(h.ask({'do': 'this'}, 20)['pid'], flush=True); time.sleep(60)\n")
    import subprocess
    with subprocess.Popen([sys.executable, "-c", starter, PROGRAM, str(folder), json.dumps(LINK), json.dumps(RESTART),
                           json.dumps(dataclasses.astuple(TERMS))], stdout=subprocess.PIPE, text=True) as owner:
        pid = int(owner.stdout.readline())
        owner.kill()
    _until(lambda: not psutil.pid_exists(pid), 15.0)


def test_one_already_serving_is_used_whatever_memory_says(make):
    pid = make().ask({"do": "this"}, LIMIT_S)["pid"]

    async def no():
        return False, "memory verdict HIGH"
    assert make(admit=no).ask({"do": "this"}, LIMIT_S)["pid"] == pid


def test_without_room_it_is_not_started_and_says_why(folder, make):
    async def no():
        return False, "memory verdict HIGH"
    with pytest.raises(hl.Unavailable, match="not started: memory verdict HIGH"):
        make(admit=no).ask({"do": "this"}, LIMIT_S)
    assert _notes(folder) == []


@pytest.mark.parametrize("error", [OSError("no disk"), StateDirError("not private")])
def test_a_place_that_cannot_be_had_is_unavailable(make, error):
    def nowhere():
        raise error
    with pytest.raises(hl.Unavailable, match=f"not started: {error}"):
        make(where=nowhere).ask({"do": "this"}, LIMIT_S)


def test_a_program_that_cannot_run_or_never_serves_is_unavailable(folder, make):
    with pytest.raises(hl.Unavailable, match="could not be started"):
        make(where=lambda: (folder, [str(folder / "none")])).ask({"do": "this"}, LIMIT_S)
    mute = [sys.executable, "-c", "import time; time.sleep(30)", str(folder)]
    with pytest.raises(hl.Unavailable, match="does not answer"):
        make(where=lambda: (folder, mute), start_timeout_s=0.3, stop_grace_s=0.2).ask({"do": "this"}, LIMIT_S)


def test_one_that_ends_as_it_starts_is_said_at_once(folder, make):
    began = time.monotonic()
    with pytest.raises(hl.Unavailable, match=r"it ended as it started \(exit 7, see .*helper.log"):
        make(where=lambda: (folder, [sys.executable, "-c", "raise SystemExit(7)"])).ask({"do": "this"}, LIMIT_S)
    assert time.monotonic() - began < 10, "not the 15 s a start may take"


def test_on_windows_it_says_so(make, monkeypatch):
    helper = make()
    monkeypatch.setattr(hl.sys, "platform", "win32")
    with pytest.raises(hl.Unavailable, match="no helper programs on this system"):
        helper.ask({"do": "this"}, LIMIT_S)


def test_prewarm_returns_at_once_and_a_failed_one_is_only_said(folder, make, caplog):
    make().prewarm()
    _until(lambda: "start" in _notes(folder))

    async def no():
        return False, "no room"
    other = folder / "other"
    with caplog.at_level(logging.INFO, "JARVIS.Helper"):
        make(admit=no, where=lambda: (other, [])).prewarm()
        _until(lambda: "not up: not started: no room" in caplog.text)


@pytest.mark.parametrize("tier, goes", [("ELEVATED", True), ("HIGH", False), ("CRITICAL", False), (None, True)])
def test_it_is_not_started_from_the_tier_on_at_which_it_would_leave(monkeypatch, tier, goes):
    monkeypatch.setattr(sovereign_state, "fresh_tier", lambda: (tier, "said"))
    assert asyncio.run(hl.room_for("oracle")) == (goes, "said")


def test_memory_ends_it_at_its_judges_tier(monkeypatch):
    readings = [types.SimpleNamespace(state=None)] + [
        types.SimpleNamespace(state=types.SimpleNamespace(pressure_tier=tier)) for tier in ("ELEVATED", "HIGH", "CRITICAL")]

    async def watch(*_args, **_kwargs):
        for reading in readings:
            yield reading
    monkeypatch.setattr(sovereign_state, "watch", watch)
    shed = []
    asyncio.run(hp.follow_memory("oracle", shed.append))
    assert shed == ["memory is HIGH"]


def test_when_memory_cannot_be_followed_that_is_said(caplog):
    async def go():
        async def broken():
            raise ValueError("no such tier")
        task = asyncio.ensure_future(broken())
        await asyncio.wait([task])
        hp._unwatched(task)
    asyncio.run(go())
    assert "memory is not watched" in caplog.text


@pytest.fixture
def links(monkeypatch):
    """Every link that is made, and those that were let go of."""
    made, closed = [], []

    class Link(hl._Link):
        def __init__(self, *args):
            super().__init__(*args)
            made.append(self)

        async def close(self):
            closed.append(self)
            await super().close()
    monkeypatch.setattr(hl, "_Link", Link)
    return made, closed


def test_one_link_serves_and_no_link_is_left_behind(folder, make, links):
    made, closed = links
    helper = make()
    pid = helper.ask({"do": "this"}, LIMIT_S)["pid"]
    helper.ask({"do": "that"}, LIMIT_S)
    assert len(made) == 1 and helper._asked == {}
    os.kill(pid, signal.SIGKILL)
    _until(lambda: closed == made)
    helper.ask({"do": "this"}, LIMIT_S)
    helper.close()
    assert len(made) == 2 and set(closed) == set(made)
    _until(lambda: "helper-link" not in [t.name for t in threading.enumerate()])


def test_who_used_anothers_program_lets_go_of_it_and_leaves_it_running(make, links):
    made, closed = links
    first, second = make(), make()
    pid = first.ask({"do": "this"}, LIMIT_S)["pid"]
    assert second.ask({"do": "this"}, LIMIT_S)["pid"] == pid
    second.close()
    assert closed == [made[1]] and first.ask({"do": "that"}, LIMIT_S)["pid"] == pid


def test_a_link_that_hears_nobody_is_let_go_of_and_one_is_started(folder, make, links):
    """Something listens there and says nothing: it is not waited for longer than a handshake."""
    with socket.socket(socket.AF_UNIX) as mute:
        mute.bind(str(folder / hp.SOCKET))
        mute.listen()
        helper = make(handshake_timeout_s=0.3)
        assert helper.ask({"do": "this"}, LIMIT_S)["did"] == "this"
    made, closed = links
    assert len(made) == 2 and closed == made[:1]


def test_one_start_for_all_who_wait(folder, make, monkeypatch):
    helper, starts = make(), []
    real = helper._launched
    monkeypatch.setattr(helper, "_launched", lambda *a: starts.append(1) or real(*a))

    async def go():
        await asyncio.gather(*(helper.ask_async({"do": "a"}, LIMIT_S) for _ in range(4)))
    asyncio.run(go())
    assert starts == [1]


def test_each_start_waits_its_turn_and_a_good_one_is_told(make, monkeypatch):
    helper, said = make(), []

    class Turns:
        starts = 0
        def crash_looping(self): return ""
        def delay_s(self, *, first): said.append(("first", first)); return 0.3
        def started(self): self.starts += 1; said.append("started")
        def came_up(self): said.append("came up")
    helper._restarts = Turns()
    began = time.monotonic()
    helper.ask({"do": "this"}, LIMIT_S)
    assert said == [("first", True), "started", "came up"] and time.monotonic() - began >= 0.3


def test_a_folder_it_makes_is_this_users_only(folder, make):
    new = folder / "new"
    command = [sys.executable, "-c", PROGRAM, str(new), json.dumps(dataclasses.astuple(TERMS))]
    make(where=lambda: (new, command)).ask({"do": "this"}, LIMIT_S)
    assert stat.S_IMODE(new.stat().st_mode) == 0o700 and stat.S_IMODE((new / hp.LOCK).stat().st_mode) == 0o600


def test_one_that_takes_its_time_to_fail_is_still_told_apart(folder, make):
    slow = "import os, sys, time; os.close(int(sys.argv[-1])); time.sleep(0.4); sys.exit(7)"
    with pytest.raises(hl.Unavailable, match="exit 7"):
        make(where=lambda: (folder, [sys.executable, "-c", slow])).ask({"do": "this"}, LIMIT_S)


@pytest.mark.skipif(not os.path.isdir("/dev/fd"), reason="open files cannot be counted")
def test_a_start_that_fails_leaves_no_file_open(folder, make):
    helper = make(where=lambda: (folder, [str(folder / "none")]), restart={**RESTART, "limit": 50})

    def fails():
        with pytest.raises(hl.Unavailable):
            helper.ask({"do": "this"}, LIMIT_S)
    fails()
    before = len(os.listdir("/dev/fd"))
    for _ in range(6):
        fails()
    assert len(os.listdir("/dev/fd")) < before + 6


def test_what_is_heard_too_late_or_of_an_old_link_changes_nothing(make):
    async def go():
        helper, loop = make(), asyncio.get_running_loop()
        helper._heard(types.SimpleNamespace(type="answer", payload={"id": 99}))
        waits, done = loop.create_future(), loop.create_future()
        done.set_result({})
        helper._asked = {1: waits, 2: done}
        helper._heard(types.SimpleNamespace(type="answer", payload={"id": 2}))

        class Old:
            async def close(self): pass
        old, new = Old(), Old()
        helper._link = new
        helper._lost(old)
        assert helper._link is new and not waits.done()
        helper._lost(new)
        assert helper._link is None and isinstance(waits.exception(), hl._Gone)
        helper._asked = {}
    asyncio.run(go())


def test_the_pace_is_the_policys():
    pace = hl.Pace(LINK, RESTART, 15.0, TERMS)
    assert [pace.reconnect_base_s(), pace.reconnect_cap_s(), pace.heartbeat_s(), pace.handshake_timeout_s(),
            pace.max_frame_bytes()] == [0.01, 0.05, 30.0, 5.0, 65536]


class _Echo:
    hello = {"made": "here"}

    def __init__(self, stay):
        self.stay, self.began, self.cut = stay, asyncio.Event(), asyncio.Queue()

    async def answer(self, wanted):
        self.began.set()
        try:
            await asyncio.sleep(wanted.get("s", 0))
        except asyncio.CancelledError:
            self.cut.put_nowait(wanted["id"])
            raise
        return {"got": wanted["id"]}

    async def close(self):
        pass


def _served(folder, monkeypatch, talk, *, ready_fd=None, **terms):
    """Serve an _Echo in this process while *talk* (the _Echo, a way to connect) runs; why it was over."""
    async def go():
        made = []
        watched = asyncio.Event()

        async def quiet(_judge, _shed):
            try:
                await asyncio.sleep(60)
            finally:
                watched.set()
        monkeypatch.setattr(hp, "follow_memory", quiet)
        agreed = dataclasses.replace(TERMS, **terms)
        serving = asyncio.ensure_future(hp.serve(folder, agreed, lambda stay: made.append(_Echo(stay)) or made[0], ready_fd))
        while not (folder / hp.SOCKET).exists():
            await asyncio.sleep(0.01)
        heard = asyncio.Queue()

        async def connect():
            link = hl._Link(hl.Pace(LINK, RESTART, 5.0, agreed), folder)
            link.on("*", lambda f: heard.put_nowait(f.payload))
            await link.start()
            assert await link.wait_connected(5)
            return link
        await talk(made[0], connect, heard)
        made[0].stay.end("done")
        why = await asyncio.wait_for(serving, 10)
        await asyncio.wait_for(watched.wait(), 5)
        return why
    return asyncio.run(go())


async def _of(heard, kind):
    while True:
        said = await asyncio.wait_for(heard.get(), 5)
        if said["type"] == kind:
            return said


def test_the_talk_at_the_desk(folder, monkeypatch):
    """Words it does not know are passed over, a number can be used again, and what is done is forgotten."""
    desks, real = [], hp.Desk
    monkeypatch.setattr(hp, "Desk", lambda *a: desks.append(real(*a)) or desks[0])

    async def talk(echo, connect, heard):
        link = await connect()
        assert (await _of(heard, "hello"))["made"] == "here"
        await link.send({"type": "forget", "id": 5})
        await link.send({"type": "whistle", "id": 6})
        for _ in range(2):
            await link.send({"type": "ask", "id": 7})
            assert (await _of(heard, "answer"))["got"] == 7
            await asyncio.sleep(0)
        assert echo.stay._busy == 0 and echo.cut.empty() and not desks[0]._answering
        await link.close()
    assert _served(folder, monkeypatch, talk) == "done"


@pytest.mark.parametrize("name", [None, "7", 1])
def test_a_request_without_a_number_of_its_own_ends_the_connection_and_what_it_asked(folder, monkeypatch, name):
    async def talk(echo, connect, heard):
        link, lost = await connect(), asyncio.Event()
        link.on("link_down", lambda _f: lost.set())
        await link.send({"type": "ask", "id": 1, "s": 60})
        await asyncio.wait_for(echo.began.wait(), 5)
        await link.send({"type": "ask", "id": name})
        await asyncio.wait_for(lost.wait(), 5)
        assert await asyncio.wait_for(echo.cut.get(), 5) == 1
        await link.close()
    assert _served(folder, monkeypatch, talk) == "done"


def test_who_cannot_prove_the_key_is_hung_up_on(folder, monkeypatch):
    async def talk(_echo, _connect, _heard):
        reader, writer = await asyncio.open_unix_connection(str(folder / hp.SOCKET))
        writer.write(b"\0" * 64)
        assert await asyncio.wait_for(reader.read(), 3) == b""
        writer.close()
    assert _served(folder, monkeypatch, talk) == "done"


def test_work_keeps_it_and_quiet_ends_it(folder, monkeypatch):
    async def talk(echo, connect, heard):
        link = await connect()
        await link.send({"type": "ask", "id": 1, "s": 0.5})
        assert (await _of(heard, "answer"))["got"] == 1
        assert await asyncio.wait_for(echo.stay.over(), 5) == "idle"
        await link.close()
    assert _served(folder, monkeypatch, talk, idle_unload_s=0.25) == "idle"


def test_it_says_once_that_it_serves_and_closes_that_way(folder, monkeypatch):
    read, write = os.pipe()

    async def talk(*_):
        pass
    _served(folder, monkeypatch, talk, ready_fd=write)
    with open(read, "rb") as said:
        assert said.read() == b"ready\n"
    with pytest.raises(OSError):
        os.fstat(write)


def test_serving_goes_on_when_memory_cannot_be_watched_and_says_so(folder, monkeypatch, caplog):
    async def go():
        async def broken(_judge, _shed):
            raise ValueError("no such tier")
        monkeypatch.setattr(hp, "follow_memory", broken)
        return await asyncio.wait_for(hp.serve(folder, dataclasses.replace(TERMS, idle_unload_s=0.2), _Echo), 10)
    assert asyncio.run(go()) == "idle" and "memory is not watched" in caplog.text


def test_one_never_asked_leaves_and_a_watch_that_was_ended_is_no_trouble(caplog):
    async def go():
        assert await asyncio.wait_for(hp.Stay(0.05).over(), 5) == "idle"
        task = asyncio.ensure_future(asyncio.sleep(60))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait([task])
        hp._unwatched(task)
    asyncio.run(go())
    assert caplog.text == ""


def test_a_key_left_half_made_does_not_stop_the_next(folder):
    (folder / (hp.KEY + ".new")).write_text("half")
    key = hp.new_key(folder)
    assert (folder / hp.KEY).read_text() == key.hex() and len(key) == 32 and hp.new_key(folder) != key


def test_the_first_reason_to_leave_stands_and_work_in_hand_keeps_it():
    async def go():
        stay = hp.Stay(0.05)
        stay.begin(), stay.begin(), stay.done()
        await asyncio.sleep(0.15)
        assert not stay._over.done()
        stay.done()
        assert await asyncio.wait_for(stay.over(), 5) == "idle"
        stay.end("later")
        return await stay.over()
    assert asyncio.run(go()) == "idle"
