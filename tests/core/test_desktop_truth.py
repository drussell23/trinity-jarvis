"""The user's displays, Spaces and windows as they ARE -- and yabai read correctly.

2026-11-15: "Yabai query error: Expecting value: line 2 column 1" (08:48:57)
and an afternoon of empty answers were yabai's answer with no active display
-- the screens asleep -- an unterminated "[" (src/display_manager.c opens the
list and closes it only inside its loop over active displays). And JARVIS
described Spaces it could not see. desktop_truth is the one client and the
one snapshot; every test here runs against a fake yabai socket or a fake
client, never the real one.
"""
from __future__ import annotations

import asyncio
import os
import struct
import tempfile
import types
from pathlib import Path
from typing import Dict, List

import pytest

from backend.core import desktop_truth as dt
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.core.desktop_watch import DesktopState, apply


# -- reading yabai's answers -------------------------------------------------------------------------

@pytest.mark.parametrize("raw,status", [
    (b'[{"id":1}]\n', dt.OK),
    (b"[\n", dt.NO_ACTIVE_DISPLAY),                 # no active display: the list opened, nothing listed
    (b"[", dt.NO_ACTIVE_DISPLAY),
    (b"\x07unknown command '--x' for domain 'query'\n", dt.FAILED),
    (b'{"id":', dt.MALFORMED),
])
def test_an_answer_is_read_for_what_it_is(raw, status):
    got, data, error = dt.classify(raw)
    assert got == status
    if status == dt.NO_ACTIVE_DISPLAY:
        assert data == []
    if status == dt.FAILED:
        assert error.startswith("unknown command")


class FakeYabai:
    """A unix socket speaking yabai's protocol (src/yabai.c client_send_message)."""

    def __init__(self, answers: Dict[tuple, bytes], *, silent: bool = False) -> None:
        self.dir = tempfile.mkdtemp(prefix="jvy", dir="/tmp")      # AF_UNIX paths are short
        self.path = os.path.join(self.dir, "y.sock")
        self.answers, self.silent, self.seen = answers, silent, []
        self.server = None

    async def start(self):
        self.server = await asyncio.start_unix_server(self._client, path=self.path)

    async def _client(self, reader, writer):
        length = struct.unpack("=i", await reader.readexactly(4))[0]
        body = await reader.readexactly(length)
        assert body.endswith(b"\0\0")
        args = tuple(a.decode() for a in body[:-1].split(b"\0")[:-1])
        self.seen.append(args)
        if self.silent:
            await asyncio.sleep(30)
        writer.write(self.answers.get(args, b"\x07unknown\n"))
        await writer.drain()
        writer.close()

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()


def test_the_client_speaks_yabais_protocol(monkeypatch):
    async def run():
        fake = FakeYabai({("query", "--displays"): b'[{"id":1,"index":1}]\n', ("query", "--spaces"): b"[\n"})
        await fake.start()
        monkeypatch.setenv("JARVIS_YABAI_SOCKET", fake.path)
        try:
            displays = await dt.yabai_ask("query", "--displays")
            spaces = await dt.yabai_ask("query", "--spaces")
            refused = await dt.yabai_ask("query", "--nonsense")
            sync = await asyncio.to_thread(dt.yabai_ask_sync, "query", "--displays")
        finally:
            await fake.stop()
        return fake.seen, displays, spaces, refused, sync

    seen, displays, spaces, refused, sync = asyncio.run(run())
    assert ("query", "--displays") in seen
    assert displays.ok and displays.data == [{"id": 1, "index": 1}]
    assert spaces.status == dt.NO_ACTIVE_DISPLAY and refused.status == dt.FAILED
    assert sync.ok and sync.data == displays.data            # one classification, both clients


def test_no_socket_and_no_answer_are_said_as_such(monkeypatch):
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", "/tmp/jvy-no-such.sock")
    assert asyncio.run(dt.yabai_ask("query", "--spaces")).status == dt.UNREACHABLE
    assert dt.yabai_ask_sync("query", "--spaces").status == dt.UNREACHABLE

    async def silent():
        fake = FakeYabai({}, silent=True)
        await fake.start()
        monkeypatch.setenv("JARVIS_YABAI_SOCKET", fake.path)
        try:
            return await dt.yabai_ask("query", "--spaces", timeout=0.2)
        finally:
            await fake.stop()
    assert asyncio.run(silent()).status == dt.TIMEOUT


# -- the snapshot ------------------------------------------------------------------------------------

DISPLAYS = ({"id": 1, "name": "Built-in Retina Display", "main": True, "frame": (0, 0, 1440, 900),
             "visible": (0, 25, 1440, 875)},
            {"id": 21, "name": "JARVIS GHOST", "main": False, "frame": (1440, 0, 2560, 1440),
             "visible": (1440, 0, 2560, 1440)})
YD = [{"id": 1, "index": 1, "spaces": [1, 2, 3, 4, 5]}, {"id": 21, "index": 2, "spaces": [6]}]
YS = [{"index": i, "display": 1, "is-visible": i == 4} for i in (1, 2, 3, 4, 5)] + \
     [{"index": 6, "display": 2, "is-visible": True}]
YW = [{"id": 10, "pid": 100, "app": "Terminal", "title": "zsh", "space": 4, "display": 1, "is-visible": True},
      {"id": 11, "pid": 101, "app": "Code", "title": "console_view.py", "space": 5, "display": 1,
       "is-visible": False},
      {"id": 12, "pid": 102, "app": "1Password", "title": "Bank login", "space": 5, "display": 1,
       "is-visible": False},
      {"id": 13, "pid": 103, "app": "Safari", "title": "Docs", "space": 6, "display": 2, "is-visible": True}]


class Watch:
    def __init__(self, state):
        self.state, self.subscribers = state, []

    def subscribe(self, cb):
        self.subscribers.append(cb)
        return lambda: None


def ask_with(answers: Dict[str, dt.YabaiReply]):
    calls: List[tuple] = []

    async def ask(*args, timeout=None):
        calls.append(args)
        return answers[args[1]]
    ask.calls = calls
    return ask


def ok(data):
    return dt.YabaiReply(dt.OK, data)


def state():
    return DesktopState(displays=DISPLAYS, running=({"app": "1Password", "pid": 102, "bundle": "com.1password.1password"},))


@pytest.fixture(autouse=True)
def _protected(monkeypatch):
    monkeypatch.setattr(dt, "_protected", lambda bundle: bundle == "com.1password.1password")


def source(judge):
    return dt.DesktopTruthSource(ask=ask_with({"--displays": ok(YD), "--spaces": ok(YS), "--windows": ok(YW)}),
                                 watch=Watch(state()), judge=judge)


def all_clean(pids):
    return {pid: CLEAN for pid in pids}


def test_only_a_title_confirmed_clean_is_told_and_every_title_stays_usable_here():
    asked = []

    def judge(pids):
        asked.append(pids)
        return {100: CLEAN, 101: sensitive("private_app"), 103: unknown("page_address_unread")}
    truth = asyncio.run(source(judge).truth())
    notes = truth.notes()
    assert asked == [frozenset({100, 101, 103})]                         # 1Password's title was never read
    assert 'Terminal "zsh" (Space 4)' in notes
    assert "Code (its title stays on this Mac) (Space 5)" in notes and "Safari (its title stays on this Mac)" in notes
    assert "console_view.py" not in notes and "Docs" not in notes and "1Password (Space 5)" in notes
    assert {w.id: w.title for w in truth.windows} == {10: "zsh", 11: "console_view.py", 12: None, 13: "Docs"}


def test_when_titles_cannot_be_judged_none_is_told(caplog):
    def judge(_pids):
        raise RuntimeError("zsh")
    src = source(judge)
    truth = asyncio.run(src.truth())
    assert "zsh" not in truth.notes() and "console_view.py" not in truth.notes() and "Terminal" in truth.notes()
    assert "RuntimeError" in caplog.text and "zsh" not in caplog.text


def test_an_app_the_judge_does_not_answer_for_has_its_title_kept():
    notes = asyncio.run(source(lambda pids: {101: CLEAN}).truth()).notes()
    assert '"console_view.py"' in notes and "zsh" not in notes


def test_a_window_nobody_judged_is_kept_and_without_titles_nobody_is_asked():
    assert dt.Window(1, "Notes", "Groceries", None, 1, True).title_egress == unknown("title_unjudged")
    src = source(lambda pids: pytest.fail("asked"))
    bare = (dt.Window(1, "Notes", None, None, 1, True, pid=5), dt.Window(2, "Notes", "Groceries", None, 1, True))
    assert asyncio.run(src._judged(bare)) == bare


def test_a_snapshot_is_kept_judged_and_only_while_nothing_changed():
    async def go():
        src = source(all_clean)
        first = await src.truth()
        kept = src._cached is first and await src.truth() is first

        def changing(pids):
            src.invalidate()
            return all_clean(pids)
        src._judge = changing
        src.invalidate()
        await src.truth()
        return kept, src._cached
    assert asyncio.run(go()) == (True, None)


def test_titles_are_judged_by_the_sending_rule(monkeypatch):
    from backend.vision import window_facts
    monkeypatch.setattr(window_facts, "words_verdicts", all_clean)
    assert dt.DesktopTruthSource(ask=ask_with({}))._judge(frozenset({7})) == {7: CLEAN}


def test_the_snapshot_is_what_macos_and_yabai_say():
    src = source(all_clean)
    truth = asyncio.run(src.truth())
    builtin, ghost = truth.displays
    assert (builtin.id, builtin.space_in_view, builtin.spaces, builtin.is_ghost) == (1, 4, (1, 2, 3, 4, 5), False)
    assert (ghost.id, ghost.space_in_view, ghost.is_ghost) == (21, 6, True)
    by_id = {w.id: w for w in truth.windows}
    assert by_id[10].reachable and not by_id[11].reachable and by_id[13].reachable
    assert by_id[12].title is None                          # a protected app's title is never told
    notes = truth.notes()
    assert 'The user\'s display "Built-in Retina Display" (main): Space 4 is in view' in notes
    assert "JARVIS's own virtual display \"JARVIS GHOST\" (not the user's" in notes
    assert "Windows on a Space in view (these can be looked at): Terminal \"zsh\" (Space 4)" in notes
    assert "known by title only" in notes and 'Code "console_view.py" (Space 5)' in notes
    assert "Bank login" not in notes and "Windows on JARVIS's virtual display: Safari" in notes


def test_screens_asleep_is_a_fact_not_an_error():
    asleep = dt.YabaiReply(dt.NO_ACTIVE_DISPLAY, [])
    restarts = []

    async def restart():
        restarts.append(1)
        return True
    src = dt.DesktopTruthSource(ask=ask_with({"--displays": asleep, "--spaces": asleep, "--windows": asleep}),
                                watch=Watch(state()), restart=restart)
    for _ in range(5):
        src.invalidate()
        truth = asyncio.run(src.truth())
    # Sleep is a fact, never an error: nothing "could not be read", and never
    # "restart yabai". (The windows then come from the window server, which
    # says where each is -- not its Space.)
    assert truth.screens_asleep and restarts == []
    assert all("window server" in why and "could not" not in why for why in truth.unknown)
    assert truth.notes().count("asleep") == 1


def test_an_unanswering_yabai_is_said_unknown_and_revived_only_after_several_reads(monkeypatch):
    """The truth asks the one revive after RECOVER_AFTER unanswered reads in a
    row (the streak starts again after each ask); whether anything runs, and
    how often, is the revive's (policy + backoff: tests/core/test_yabai_service.py)."""
    monkeypatch.setenv("JARVIS_YABAI_RECOVER_AFTER", "3")
    down = dt.YabaiReply(dt.UNREACHABLE, error="ConnectionRefusedError")
    restarts = []

    async def restart():
        restarts.append(1)
        return False
    src = dt.DesktopTruthSource(ask=ask_with({"--displays": down, "--spaces": down, "--windows": down}),
                                watch=Watch(state()), restart=restart)
    for _ in range(7):
        src.invalidate()
        truth = asyncio.run(src.truth())
    assert restarts == [1, 1]                                # after the third read, and the sixth
    assert any("do not say which Space anything is on" in u for u in truth.unknown)
    assert all(d.space_in_view is None for d in truth.displays)


def test_a_desktop_event_makes_the_snapshot_stale():
    ask = ask_with({"--displays": ok(YD), "--spaces": ok(YS), "--windows": ok(YW)})
    watch = Watch(state())
    src = dt.DesktopTruthSource(ask=ask, watch=watch)
    asyncio.run(src.truth())
    asyncio.run(src.truth())
    assert len(ask.calls) == 3                                # cached: one read of each
    watch.subscribers[0](types.SimpleNamespace(kind="space_changed"))
    asyncio.run(src.truth())
    assert len(ask.calls) == 6


def test_without_the_watcher_which_display_is_which_is_unknown():
    src = dt.DesktopTruthSource(ask=ask_with({"--displays": ok(YD), "--spaces": ok(YS), "--windows": ok(YW)}),
                                watch=Watch(DesktopState()))
    truth = asyncio.run(src.truth())
    assert truth.displays == () and any("Which display is which is unknown" in u for u in truth.unknown)


def test_the_watcher_says_when_the_screens_sleep_and_wake():
    st, _ = apply(None, {"event": "state", "displays": list(DISPLAYS)})
    st, _ = apply(st, {"event": "screens_slept"})
    assert st.screens_asleep
    st, _ = apply(st, {"event": "screens_woke"})
    assert not st.screens_asleep
    src = (Path(__file__).resolve().parents[2] / "backend/ghost_hands/desktop_watcher.py").read_text()
    assert "NSWorkspaceScreensDidSleepNotification" in src and "NSWorkspaceScreensDidWakeNotification" in src


def test_the_brains_and_the_vision_prompt_are_given_the_truth():
    import inspect

    from backend.core import voice_two_brain as vtb
    from backend.vision import screen_question as sq
    assert "desktop_notes()" in inspect.getsource(vtb.VoiceTurn.run)
    src = inspect.getsource(sq._answer_about_screen)            # inside the screen question's budget scope
    assert "_what_it_shows()" in src and "_desktop_notes()" in src and "can't" in src
