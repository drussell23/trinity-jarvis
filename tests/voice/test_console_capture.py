"""A voice calibration session starts from a key in JARVIS's own terminal, never by voice.

Operator decision 2026-11-15: the liveness evidence ACE needs (a genuine
capture session) is started with a key at the Mac's keyboard -- the same
attestation as running ``enroll_voiceprint adversarial capture`` in a
terminal there -- and kept only by the operator's answer on that keyboard.
The CLI and the key drive ONE session lifecycle (``CaptureSession``).

Nothing here touches the real voiceprint directory (``JARVIS_VOICEPRINT_DIR``
is a tmp path) or a real microphone.
"""
from __future__ import annotations

import inspect
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import console_view as cv
from backend.voice_unlock import adversarial_capture as ac
from backend.voice_unlock import console_capture as cc
from backend.voice_unlock import raw_tap_enrollment as rte

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "voiceprint"))
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_CLI_POLL_MS", "10")
    for name in ("JARVIS_CONSOLE_CAPTURE_KEY", "JARVIS_CONSOLE_KEEP_KEY", "JARVIS_CONSOLE_DISCARD_KEY"):
        monkeypatch.delenv(name, raising=False)
    registered = list(cv._REGISTERED)
    cc.reset_for_tests()
    yield
    cc.reset_for_tests()
    cv._REGISTERED[:] = registered
    cv._MODAL.clear()
    cv._OPERATOR[:] = [a for a in cv._OPERATOR if any(a is r[1] for r in registered)]
    cv._OPERATOR_HOLDERS.clear()
    cv._remote_listeners.clear()


def until(predicate, limit: float = 5.0) -> None:
    end = time.monotonic() + limit
    while not predicate():
        assert time.monotonic() < end, "timed out waiting"
        time.sleep(0.01)


# -- the terminal's keys: registered, held, resolved at each press -------------------------------

def test_keys_are_registered_held_over_and_released():
    calls: List[str] = []
    cv.register_key(lambda: "q", lambda: calls.append("q"), lambda: "do q")
    assert "q do q" in cv.key_hint() and "v view" in cv.key_hint()
    cv.hold_keys("owner", {"q": (lambda: calls.append("held"), "held q"), "y": (lambda: calls.append("y"), "yes")})
    cv.key_bindings()["q"]()
    assert calls == ["held"] and "y yes" in cv.key_hint()
    cv.release_keys("owner")
    cv.key_bindings()["q"]()
    assert calls == ["held", "q"] and "yes" not in cv.key_hint()


def test_a_listener_answers_keys_registered_after_it_started():
    keys = cv.ConsoleKeys()                       # no fixed table: the process's keys, at each press
    pressed: List[str] = []
    cv.register_key(lambda: "z", lambda: pressed.append("z"), lambda: "z")
    keys.handle("Z")
    assert pressed == ["z"]
    assert not cv.ConsoleKeys().start() or cv.keys_listening()   # under pytest stdin is not a terminal


# -- one session lifecycle ----------------------------------------------------------------------

@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(ac, "capture_target", lambda channel, speaker="": ("speaker_primary", channel))


def test_a_session_is_a_grant_renewed_while_it_runs_and_revoked_when_it_ends(owner):
    s = ac.CaptureSession.open(kind="genuine", channel="jarvis-audiod", tty="/dev/ttys009")
    g, _ = rte.read_grant()
    assert g is not None and g.purpose == rte.PURPOSE_ADVERSARIAL and g.tty == "/dev/ttys009"
    assert g.labels == {"kind": "genuine_live"} and g.speaker == "speaker_primary"
    assert s.renew()
    s.close()
    assert rte.read_grant()[0] is None and not s.renew()            # over: keeps nothing more


def test_a_second_session_is_refused_while_one_is_open(owner):
    first = ac.CaptureSession.open(kind="genuine", channel="jarvis-audiod", tty="")
    with pytest.raises(ac.CaptureRefused, match="another session"):
        ac.CaptureSession.open(kind="genuine", channel="jarvis-audiod", tty="")
    first.discard()


def test_labels_that_do_not_say_what_is_captured_are_refused(owner):
    with pytest.raises(ac.CaptureRefused, match="--source"):
        ac.CaptureSession.open(kind="replay", channel="jarvis-audiod", tty="")
    assert rte.read_grant()[0] is None


def test_no_voiceprint_to_test_is_refused(monkeypatch):
    monkeypatch.setattr(ac, "owner_on", lambda channel, speaker="": None)
    monkeypatch.setattr(ac, "get_voiceprint_ledger", lambda: type("L", (), {"anchor_verdict": lambda self: None})())
    with pytest.raises(ac.CaptureRefused, match="enroll first"):
        ac.CaptureSession.open(kind="genuine", channel="jarvis-audiod", tty="")


def test_the_cli_drives_the_same_session():
    from backend.voice_unlock import enroll_voiceprint as ev
    src = inspect.getsource(ev._capture)
    assert "CaptureSession.open" in src and "issue_grant" not in src and "renew_grant" not in src


# -- the key's state machine -------------------------------------------------------------------------

class FakeSession:
    def __init__(self, rows: int = 2) -> None:
        self.speaker, self.channel = "speaker_primary", "jarvis-audiod"
        self.labels = {"kind": "genuine_live"}
        self._rows = [{"row": i} for i in range(rows)]
        self.reports: List[Dict[str, Any]] = [{"event": "sample", "text": "sample 1 taken", "count": 1}]
        self.closed = self.kept = self.discarded = False
        self.renewals = 0

    def progress(self):
        out, self.reports = self.reports, []
        return out

    def renew(self):
        self.renewals += 1
        return True

    def close(self):
        self.closed = True

    def rows(self):
        return self._rows

    def keep(self):
        self.closed = self.kept = True
        return {"seq": 42}

    def discard(self):
        self.closed = self.discarded = True


@pytest.fixture
def narrated(monkeypatch):
    said: List[tuple] = []
    monkeypatch.setattr(cc, "_say", lambda text, tone="note": said.append((tone, text)))
    monkeypatch.setattr(cc, "readiness_lines", lambda speaker, channel: ["liveness: confirmed for learning"])
    return said


def _with(monkeypatch, session):
    monkeypatch.setattr(ac.CaptureSession, "open", classmethod(lambda cls, **kw: session))
    cc.install()
    return cc.get_console_capture()


def test_the_key_opens_a_genuine_session_and_the_same_key_stops_it(monkeypatch, narrated):
    session = FakeSession()
    opened: Dict[str, Any] = {}
    monkeypatch.setattr(ac.CaptureSession, "open", classmethod(lambda cls, **kw: (opened.update(kw), session)[1]))
    cc.install()
    ctl = cc.get_console_capture()
    cv.key_bindings()["c"]()
    until(lambda: ctl.state is cc.State.CAPTURING and session.renewals > 0)
    assert opened["kind"] == "genuine" and "c stop calibration" in cv.key_hint()
    assert any("sample 1 taken" in t for _, t in narrated)
    cv.key_bindings()["c"]()
    until(lambda: ctl.state is cc.State.CONFIRMING)
    assert session.closed and not session.kept and not session.discarded
    assert "y keep samples" in cv.key_hint() and "n discard samples" in cv.key_hint()


def test_only_the_keep_key_keeps_and_says_what_the_print_can_do_now(monkeypatch, narrated):
    session = FakeSession()
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CAPTURING)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CONFIRMING)
    time.sleep(0.05)
    assert not session.kept                                       # no timeout, no default: waits for the operator
    cv.key_bindings()["y"]()
    until(lambda: ctl.state is cc.State.IDLE)
    assert session.kept and "keep samples" not in cv.key_hint()
    assert narrated[-1][0] == "done" and "ledger record 42" in narrated[-1][1]
    assert "liveness: confirmed for learning" in narrated[-1][1]


def test_the_discard_key_keeps_nothing(monkeypatch, narrated):
    session = FakeSession()
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CAPTURING)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CONFIRMING)
    cv.key_bindings()["n"]()
    assert session.discarded and not session.kept and ctl.state is cc.State.IDLE


def test_a_session_without_samples_asks_nothing(monkeypatch, narrated):
    session = FakeSession(rows=0)
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CAPTURING)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.IDLE)
    assert session.discarded and "no sample was taken" in narrated[-1][1]


def test_a_refused_session_says_why_and_stays_idle(monkeypatch, narrated):
    def refuse(cls, **kw):
        raise ac.CaptureRefused("another session (enroll) is open until 10:00:00; finish it first")
    monkeypatch.setattr(ac.CaptureSession, "open", classmethod(refuse))
    cc.install()
    ctl = cc.get_console_capture()
    ctl.on_key()
    until(lambda: ctl.state is cc.State.IDLE and narrated)
    assert narrated[-1][0] == "failed" and "another session" in narrated[-1][1]


def test_a_withdrawn_grant_ends_the_session_keeping_nothing(monkeypatch, narrated):
    session = FakeSession()
    session.renew = lambda: False
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.IDLE and session.discarded)
    assert "withdrawn" in narrated[-1][1]


@pytest.mark.parametrize("stage", [cc.State.CAPTURING, cc.State.CONFIRMING])
def test_jarvis_stopping_ends_a_session_keeping_nothing(monkeypatch, narrated, stage):
    session = FakeSession()
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CAPTURING)
    if stage is cc.State.CONFIRMING:
        ctl.on_key()
        until(lambda: ctl.state is cc.State.CONFIRMING)
    ctl.abort()
    assert ctl.state is cc.State.IDLE and session.discarded and not session.kept
    assert not cv._MODAL


# -- the trust boundary: a key at the Mac, never a voice -------------------------------------------

def test_nothing_on_the_voice_path_can_start_a_session():
    """Only the terminal key (registered where the voice loop is installed)
    and the hint that names it reach this module."""
    out = subprocess.run(["git", "grep", "-lE", r"(from [a-z_.]*console_capture import|import [a-z_.]*console_capture)",
                          "--", "backend", "unified_supervisor.py"],
                         cwd=str(REPO), capture_output=True, text=True).stdout.split()
    assert sorted(out) == ["backend/audio/mac_audio_daemon.py", "backend/voice_unlock/liveness_evaluator.py"]
    src = (REPO / "backend/audio/mac_audio_daemon.py").read_text()
    assert "install_capture_key()" in src and "get_console_capture().abort" in src


def test_the_waiting_hint_names_the_key_only_where_this_terminal_answers_it(monkeypatch):
    from backend.voice_unlock import liveness_evaluator as le
    monkeypatch.setattr(cc, "hint", lambda: "")
    assert le.capture_hint().startswith("python -m backend.voice_unlock.enroll_voiceprint adversarial capture")
    monkeypatch.setattr(cc, "hint", lambda: "press c in JARVIS's terminal")
    assert le.capture_hint().startswith("press c in JARVIS's terminal to record a genuine session; or python -m")


def test_the_key_is_named_wherever_an_operator_keyboard_answers_it(monkeypatch):
    cc.install()
    monkeypatch.setattr(cv, "keys_listening", lambda: False)
    assert cc.hint() == ""                                       # headless, nobody attached: the CLI's
    cv.set_remote_listener("viewer-1", True)                    # a terminal attached to the kernel
    try:
        assert cc.hint() == "press c in JARVIS's terminal"
    finally:
        cv.set_remote_listener("viewer-1", False)
    monkeypatch.setattr(cv, "keys_listening", lambda: True)     # the kernel's own terminal
    assert cc.hint() == "press c in JARVIS's terminal"


# -- operator keys from an attached terminal (limit 1) --------------------------------------------

def test_only_operator_keys_are_pressed_from_another_terminal():
    pressed: List[str] = []
    cv.register_key(lambda: "q", lambda: pressed.append(cv.key_origin()), lambda: "remote q", operator=True)
    cv.register_key(lambda: "w", lambda: pressed.append("w"), lambda: "local w")
    assert "q" in cv.operator_keys() and "w" not in cv.operator_keys() and "v" not in cv.operator_keys()
    assert cv.press_operator_key("q", origin="/dev/ttys042") and pressed == ["/dev/ttys042"]
    assert not cv.press_operator_key("w") and not cv.press_operator_key("v")       # a terminal's own keys
    assert cv.key_origin() == ""                                                    # only during the press
    cv.hold_keys("asking", {"k": (lambda: pressed.append("k"), "keep")}, operator=True)
    cv.hold_keys("local", {"l": (lambda: pressed.append("l"), "local only")})
    assert cv.operator_keys().get("k") == "keep" and "l" not in cv.operator_keys()
    cv.release_keys("asking")
    assert "k" not in cv.operator_keys()


def test_a_session_opened_from_an_attached_terminal_records_that_terminal(monkeypatch, narrated):
    session = FakeSession()
    opened: Dict[str, Any] = {}
    monkeypatch.setattr(ac.CaptureSession, "open", classmethod(lambda cls, **kw: (opened.update(kw), session)[1]))
    cc.install()
    ctl = cc.get_console_capture()
    assert cv.press_operator_key("c", origin="/dev/ttys042")
    until(lambda: ctl.state is cc.State.CAPTURING)
    assert opened["tty"] == "/dev/ttys042"
    assert cv.operator_keys().get("c") == "stop calibration"
    assert cv.press_operator_key("c", origin="/dev/ttys042")
    until(lambda: ctl.state is cc.State.CONFIRMING)
    assert set(cv.operator_keys()) >= {"y", "n"}
    assert cv.press_operator_key("y", origin="/dev/ttys042")
    until(lambda: ctl.state is cc.State.IDLE)
    assert session.kept


def test_the_key_table_follows_the_session_for_attached_terminals(monkeypatch, narrated):
    session = FakeSession()
    ctl = _with(monkeypatch, session)
    seen: List[Dict[str, str]] = []
    watcher = lambda: seen.append(dict(cv.operator_keys()))  # noqa: E731
    cv.watch_keys(watcher)
    try:
        ctl.on_key()
        until(lambda: ctl.state is cc.State.CAPTURING)
        ctl.on_key()
        until(lambda: ctl.state is cc.State.CONFIRMING)
    finally:
        cv.unwatch_keys(watcher)
    assert any(t.get("c") == "stop calibration" for t in seen)
    assert any("y" in t and "n" in t for t in seen)


def test_the_kernel_socket_serves_the_table_and_answers_only_operator_keys(monkeypatch):
    import asyncio
    import json
    import tempfile

    from backend.core import supervisor_ipc as si

    sock = Path(tempfile.mkdtemp(prefix="jv", dir="/tmp")) / "s.sock"     # AF_UNIX paths are short
    monkeypatch.setattr(si, "SOCKET_PATH", sock)
    origins: List[str] = []
    cv.register_key(lambda: "q", lambda: origins.append(cv.key_origin()), lambda: "remote q", operator=True)

    async def run():
        ipc = si.SupervisorIPC()
        await ipc.start_server()
        reader, writer = await asyncio.open_unix_connection(str(sock))

        async def event(kind):
            while True:
                e = json.loads(await asyncio.wait_for(reader.readline(), 5))
                if e.get("type") == kind:
                    return e

        for cmd in ({"cmd": "keys_listening", "on": True}, {"cmd": "keys"}):
            writer.write((json.dumps(cmd) + "\n").encode())
        table = await event("keys")
        assert {"key": "q", "name": "remote q"} in table["keys"]
        assert all(k["key"] not in ("v", "e") for k in table["keys"])
        for key in ("q", "v"):
            writer.write((json.dumps({"cmd": "key", "key": key, "tty": "/dev/ttys042"}) + "\n").encode())
        await writer.drain()
        for _ in range(200):
            if origins:
                break
            await asyncio.sleep(0.01)
        assert origins == ["/dev/ttys042"] and cv.operator_keys_listening()
        cv.hold_keys("asking", {"k": (lambda: None, "keep")}, operator=True)     # the table changes: pushed
        pushed = await event("keys")
        assert {"key": "k", "name": "keep"} in pushed["keys"]
        cv.release_keys("asking")
        writer.close()
        await writer.wait_closed()
        for _ in range(200):
            if not cv._remote_listeners:
                break
            await asyncio.sleep(0.01)
        assert not cv._remote_listeners                                          # gone with its client
        await ipc.close()

    asyncio.run(run())


def test_an_attached_terminal_holds_the_daemons_keys_and_sends_presses_back():
    import asyncio
    import json

    from backend.core import supervisor_ipc as si

    class Writer:
        def __init__(self):
            self.sent: List[Dict[str, Any]] = []

        def write(self, data):
            self.sent.append(json.loads(data.decode()))

        def is_closing(self):
            return False

    async def run():
        writer = Writer()
        fwd = si.OperatorKeyForwarder()
        fwd.attach(writer)
        assert [c["cmd"] for c in writer.sent] == ["keys_listening", "keys"]
        fwd.update([{"key": "c", "name": "calibrate voice"}])
        assert "c calibrate voice" in cv.key_hint()
        cv.key_bindings()["c"]()                          # pressed on this terminal's keyboard
        await asyncio.sleep(0.05)
        assert writer.sent[-1]["cmd"] == "key" and writer.sent[-1]["key"] == "c" and "tty" in writer.sent[-1]
        fwd.detach()
        assert "calibrate voice" not in cv.key_hint()

    asyncio.run(run())


def test_a_keep_that_fails_asks_again_and_loses_nothing(monkeypatch, narrated):
    session = FakeSession()
    attempts: List[int] = []

    def flaky_keep():
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError("the ledger is busy")
        session.kept = True
        return {"seq": 7}
    session.keep = flaky_keep
    ctl = _with(monkeypatch, session)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CAPTURING)
    ctl.on_key()
    until(lambda: ctl.state is cc.State.CONFIRMING)
    cv.key_bindings()["y"]()
    until(lambda: attempts and ctl.state is cc.State.CONFIRMING and "still here" in narrated[-1][1])
    assert not session.discarded and "y keep samples" in cv.key_hint()
    cv.key_bindings()["y"]()
    until(lambda: ctl.state is cc.State.IDLE)
    assert session.kept and "ledger record 7" in narrated[-1][1]
