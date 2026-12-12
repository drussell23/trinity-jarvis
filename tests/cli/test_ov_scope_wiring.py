"""The legacy cockpit's audio scope wiring (until Slice 6 removes the header):
the honest tracker fed from the socket, drawn by the one scope renderer, armed
by this cockpit's own verbs, and probed read-only from /senses and /organism."""
from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path

import pytest

from backend.core.ouroboros.cli import ov
from backend.core.ouroboros.ui import scope_tracker
from backend.core.ouroboros.ui.cockpit_view_model import (
    ACTIVE_VOICE, LISTENING_QUIET, MIC_OFF, STREAM_UNAVAILABLE, AudioScopeView,
)
from backend.core.ouroboros.ui.scope_gate import parse
from backend.core.ouroboros.ui.scope_tracker import ScopeTracker

S = parse({"noise_floor": 0.004, "decay_ms": 400, "heartbeat_ms": 1000, "stale_ms": 3000,
           "scope_max_hz": 20, "history_samples": 64})


@pytest.fixture
def tracker(monkeypatch):
    t = ScopeTracker(read=lambda: S)
    monkeypatch.setattr(scope_tracker, "cockpit_tracker", lambda: t)
    return t


@pytest.fixture
def shown(monkeypatch):
    out = []
    monkeypatch.setattr(ov, "_render_markup_frame", out.append)
    return out


# -- arming and the probe -------------------------------------------------------


@pytest.mark.parametrize("cmd,armed", [("wake", True), ("force_wake", True), ("ptt", True),
                                       ("sleep", False), ("ptt_stop", False)])
def test_audio_verbs_arm_and_drop_the_mic(tracker, shown, cmd, armed):
    tracker.set_armed(not armed)
    assert ov._note_scope(cmd, cmd) == cmd, "the router routes what _note_scope returns"
    assert (tracker._armed_at is not None) is armed
    assert shown == []


@pytest.mark.parametrize("cmd", [None, "flush", "barge"])
def test_other_verbs_leave_the_arm_alone(tracker, cmd):
    tracker.set_armed(True)
    assert ov._note_scope("x", cmd) == cmd
    assert tracker._armed_at is not None


@pytest.mark.parametrize("low", ["/senses", "/senses findings", "/organism"])
def test_senses_and_organism_get_the_probe(tracker, shown, low):
    ov._note_scope(low, None)
    assert len(shown) == 1
    assert shown[0].startswith("[dim]audio scope: mic off · received 0")


@pytest.mark.parametrize("low", ["/sensesx", "/goal senses", "", "senses"])
def test_other_lines_get_no_probe(tracker, shown, low):
    ov._note_scope(low, None)
    assert shown == []


def test_the_probe_is_escaped(tracker, shown):
    tracker.set_connected(True, "/tmp/[bold]x.sock")
    ov._note_scope("/senses", None)
    assert "\\[bold]" in shown[0]


def test_note_scope_never_raises(monkeypatch, shown):
    def boom():
        raise RuntimeError("no tracker")

    monkeypatch.setattr(scope_tracker, "cockpit_tracker", boom)
    ov._note_scope("/senses", "wake")
    assert shown == []


def test_the_router_notes_every_line():
    src = Path("backend/core/ouroboros/cli/ov.py").read_text(encoding="utf-8")
    body = src[src.index("def _route_operator_line("):]
    assert "cmd = _note_scope(low, _resolve_audio_verb(low, audio_verbs))" in body


# -- drawing ------------------------------------------------------------------


@pytest.mark.parametrize("state,plane,colour", [
    (ACTIVE_VOICE, "user", "cyan"), (ACTIVE_VOICE, "system", "rgb(94,224,106)"),
    (STREAM_UNAVAILABLE, "", ov._SEM["heal"]), (LISTENING_QUIET, "", "dim"), (MIC_OFF, "", "dim"),
])
def test_the_header_markup_follows_the_state(state, plane, colour):
    view = AudioScopeView(state=state, plane=plane, levels=(0.5,) if plane else ())
    markup = ov._scope_markup(view, 40)
    assert markup.startswith("  [" + colour + "]")
    from rich.text import Text
    assert Text.from_markup(markup).cell_len == 40


def test_no_view_draws_nothing():
    assert ov._scope_markup(None, 40) is None


# -- the subscription -------------------------------------------------------------


async def _server(monkeypatch):
    from backend.core.ouroboros.governance.comms.duplex import audio_state_ipc as ipc
    sock = Path(tempfile.mkdtemp(prefix="ovsw")) / "a.sock"
    monkeypatch.setenv("JARVIS_AUDIO_IPC_SOCKET", str(sock))
    server = ipc.AudioStateBroadcaster()
    if not await server.start():
        pytest.skip("cannot bind a unix socket here")
    return server, sock


async def _until(cond, tries=100):
    for _ in range(tries):
        if cond():
            return True
        await asyncio.sleep(0.01)
    return cond()


async def test_the_subscription_feeds_the_tracker(monkeypatch, tracker):
    from backend.core.ouroboros.ui.audio_scope import BrailleScope
    server, sock = await _server(monkeypatch)
    client = await ov._attach_rms_stream(BrailleScope(width=8), tracker)
    try:
        assert client is not None
        assert tracker.view().socket_path == str(sock)
        server.publish_heartbeat("capturing")
        assert await _until(lambda: tracker.view().state == LISTENING_QUIET)
        server.publish_rms(0.7, "karen")
        assert await _until(lambda: tracker.view().state == ACTIVE_VOICE)
        assert tracker.view().plane == "system"
    finally:
        await client.close()
        await server.stop()


async def test_the_keeper_waits_on_the_feed_and_reports_the_loss(monkeypatch, tracker):
    """No polling while the feed lives; when it ends the tracker hears of it
    and the keeper reconnects."""
    from backend.core.ouroboros.ui.audio_scope import BrailleScope
    server, _ = await _server(monkeypatch)
    state = {"tracker": tracker}
    keeper = asyncio.ensure_future(ov._keep_rms_stream(BrailleScope(width=8), state))
    try:
        assert await _until(lambda: getattr(state.get("rms_client"), "connected", False))
        assert tracker._connected
        await server.stop()
        assert await _until(lambda: not tracker._connected, tries=300)
    finally:
        state["closing"] = True
        keeper.cancel()
        try:
            await keeper
        except asyncio.CancelledError:
            pass
        if state.get("rms_client") is not None:
            await state["rms_client"].close()


def test_the_keeper_no_longer_polls():
    src = Path("backend/core/ouroboros/cli/ov.py").read_text(encoding="utf-8")
    body = src[src.index("async def _keep_rms_stream("):src.index("async def _bipartite_attach_loop(")]
    assert "await client.wait_closed()" in body
    assert "await asyncio.sleep(1.0)" not in body
