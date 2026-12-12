"""Tests for PhantomHardwareManager resolution control methods."""
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch


def _reading(w, h, scale):
    from backend.core import ghost_geometry
    return ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, w, h),
                                        visible=(1440, 0, w, h), scale=scale)


FIVE_K, HD_720 = (2560, 1440, 2.0), (1280, 720, 1.0)

#: The ghost as BetterDisplay lists it: virtual screen tag 153, attached as display 209.
SCREEN_TAG, DISPLAY_TAG = "153", "209"


def _screen():
    from backend.system.ghost_display_reconciler import GhostDisplay
    return GhostDisplay(tag_id=SCREEN_TAG, display_tag_id=DISPLAY_TAG, name="JARVIS GHOST", connected=True)


def _ghost(mgr, **fields):
    """The manager's record of its ghost display, MEASURED (named by its tags),
    and every re-measurement finding the same screen."""
    from backend.system.phantom_hardware_manager import VirtualDisplayInfo
    mgr._probe_existing_ghost = AsyncMock(side_effect=lambda: VirtualDisplayInfo(screen=_screen()))
    _macos(mgr)
    return MagicMock(**fields, screen=_screen())


def _macos(mgr):
    """What macOS lists, for the one way the ghost display is attached and
    the wait for it to leave (``_attach_async``, ``_await_gone``): not
    listed until it is connected, then at a corner of the user's screen; and
    dropped once it is told to disconnect."""
    readings = iter([None])
    listed = (21, (1440, 900, 1280, 720), ((0, 0, 1440, 900),))
    mgr._attached_reading = AsyncMock(side_effect=lambda: next(readings, listed))
    mgr._ghost_live = AsyncMock(return_value=False)


def _manager(monkeypatch, *readings, cli="/usr/local/bin/betterdisplaycli"):
    """A manager whose ghost display macOS reports as *readings*, in turn
    (the last one standing): the mode setter confirms against them."""
    from backend.core import desktop_truth, ghost_geometry
    from backend.system.phantom_hardware_manager import PhantomHardwareManager

    mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
    mgr._cached_cli_path = cli
    mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
    mgr.ghost_display_name = "JARVIS_GHOST"
    mgr.preferred_hidpi = False
    mgr._ghost_display_info = _ghost(mgr, resolution="1280x720")
    mgr._stats = {"resolution_changes": 0}
    left = [_reading(*r) for r in readings]

    async def current(timeout=None):
        return left.pop(0) if len(left) > 1 else left[0]
    monkeypatch.setattr(ghost_geometry, "current", current)
    monkeypatch.setattr(desktop_truth, "get_desktop_truth", lambda: MagicMock())
    monkeypatch.setenv("JARVIS_GHOST_MODE_CONFIRM_S", "0.3")
    return mgr


def _ran(code=0, out=b"OK"):
    proc = MagicMock()
    proc.returncode = code
    proc.stdout, proc.stderr = (out, b"")
    return proc


class TestSetResolution:
    @pytest.mark.asyncio
    async def test_set_resolution_sets_the_mode_and_confirms_it(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K, FIVE_K, HD_720)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()) as mock_exec:
            assert await mgr.set_resolution_async("1280x720") is True
        sent = [c.args[0] for c in mock_exec.call_args_list]
        # Each names its own object: the virtual screen's HiDPI list, the display's mode.
        assert ["set", f"-tagID={SCREEN_TAG}", "-virtualScreenHiDPI=off"] in [a[1:] for a in sent]
        assert ["set", f"-tagID={DISPLAY_TAG}", "-resolution=1280x720", "-hiDPI=off"] in [a[1:] for a in sent]
        assert mgr._ghost_display_info.resolution == "1280x720" and mgr._stats["resolution_changes"] == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("measured,changes", [
        (HD_720, False),     # macOS reports it in that mode: nothing is sent
        (FIVE_K, True),      # only the RECORD says 1280x720 (2026-11-15: the 5K ghost display)
    ])
    async def test_set_resolution_is_idempotent_by_what_macos_reports(self, monkeypatch, measured, changes):
        mgr = _manager(monkeypatch, measured, HD_720)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()) as mock_exec:
            assert await mgr.set_resolution_async("1280x720") is True
        assert mock_exec.called is changes

    @pytest.mark.asyncio
    async def test_a_mode_macos_never_reports_is_not_recorded(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = _ghost(mgr, resolution="2560x1440")
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()):
            assert await mgr.set_resolution_async("1280x720") is False
        assert mgr._ghost_display_info.resolution == "2560x1440" and mgr._stats["resolution_changes"] == 0

    @pytest.mark.asyncio
    async def test_set_resolution_no_cli_returns_false(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K, cli=None)
        assert await mgr.set_resolution_async("1280x720") is False

    @pytest.mark.asyncio
    async def test_set_resolution_handles_timeout(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        # the bounded runner's "no answer" (timed out)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=None):
            assert await mgr.set_resolution_async("1280x720") is False
        assert mgr._stats["resolution_changes"] == 0

    @pytest.mark.asyncio
    async def test_set_resolution_nonzero_returncode(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran(1, b"error")):
            assert await mgr.set_resolution_async("1280x720") is False
        assert mgr._stats["resolution_changes"] == 0


class TestDisconnect:
    @pytest.mark.asyncio
    async def test_disconnect_calls_cli(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=True)
        mgr._stats = {"disconnects": 0}

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout, mock_proc.stderr = (b"OK", b"")

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=mock_proc):
            result = await mgr.disconnect_async()
            assert result is True

    @pytest.mark.asyncio
    async def test_disconnect_idempotent(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=False)
        mgr._stats = {"disconnects": 0}

        with patch("backend.core.bounded_subprocess.run_bounded") as mock_exec:
            result = await mgr.disconnect_async()
            assert result is True
            mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_disconnect_updates_state_and_stats(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=True)
        mgr._stats = {"disconnects": 0}

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout, mock_proc.stderr = (b"OK", b"")

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=mock_proc):
            await mgr.disconnect_async()
            assert mgr._ghost_display_info.is_active is False
            assert mgr._stats["disconnects"] == 1

    @pytest.mark.asyncio
    async def test_disconnect_no_cli_returns_false(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = None
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=True)
        mgr._stats = {"disconnects": 0}
        result = await mgr.disconnect_async()
        assert result is False


class TestReconnect:
    @pytest.mark.asyncio
    async def test_reconnect_calls_connect(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K, (1024, 576, 1.0))
        mgr._ghost_display_info = _ghost(mgr, is_active=False, resolution="")
        mgr._stats = {"reconnects": 0, "resolution_changes": 0}

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()):
            result = await mgr.reconnect_async("1024x576")
            assert result is True

    @pytest.mark.asyncio
    async def test_reconnect_updates_state_and_stats(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=False, resolution="")
        mgr._stats = {"reconnects": 0, "resolution_changes": 0}
        mgr.apply_display_mode_async = AsyncMock(return_value=True)        # re-attached: back in its mode

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout, mock_proc.stderr = (b"OK", b"")

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=mock_proc):
            await mgr.reconnect_async()
            mgr.apply_display_mode_async.assert_awaited_once()
            assert mgr._ghost_display_info.is_active is True
            assert mgr._stats["reconnects"] == 1

    @pytest.mark.asyncio
    async def test_reconnect_with_resolution(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K, (1024, 576, 1.0))
        mgr._ghost_display_info = _ghost(mgr, is_active=False, resolution="1920x1080")
        mgr._stats = {"reconnects": 0, "resolution_changes": 0}

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()):
            result = await mgr.reconnect_async("1024x576")
            assert result is True
            # Reconnected, then the resolution set -- and confirmed by macOS's reading
            assert mgr._ghost_display_info.resolution == "1024x576"
            assert mgr._stats["resolution_changes"] == 1

    @pytest.mark.asyncio
    async def test_reconnect_reports_a_resolution_macos_never_shows(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = _ghost(mgr, is_active=False, resolution="1920x1080")
        mgr._stats = {"reconnects": 0, "resolution_changes": 0}

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()):
            assert await mgr.reconnect_async("1024x576") is False
        assert mgr._stats["reconnects"] == 1 and mgr._ghost_display_info.resolution == "1920x1080"

    @pytest.mark.asyncio
    async def test_reconnect_no_cli_returns_false(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = None
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=False)
        mgr._stats = {"reconnects": 0}
        result = await mgr.reconnect_async()
        assert result is False


class TestGetCurrentMode:
    @pytest.mark.asyncio
    async def test_returns_resolution_dict(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr, is_active=True, resolution="1920x1080")

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout, mock_proc.stderr = (b"resolution: 1920x1080\nconnected: true\n", b"")

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=mock_proc):
            mode = await mgr.get_current_mode_async()
            assert "resolution" in mode
            assert "connected" in mode
            assert mode["resolution"] == "1920x1080"
            assert mode["connected"] is True

    @pytest.mark.asyncio
    async def test_returns_defaults_on_error(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr)

        with patch("backend.core.bounded_subprocess.run_bounded", side_effect=Exception("boom")):
            mode = await mgr.get_current_mode_async()
            assert mode["resolution"] == "unknown"
            assert mode["connected"] is False

    @pytest.mark.asyncio
    async def test_returns_defaults_no_cli(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = None
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr)

        mode = await mgr.get_current_mode_async()
        assert mode["resolution"] == "unknown"
        assert mode["connected"] is False

    @pytest.mark.asyncio
    async def test_parses_connected_false(self):
        from backend.system.phantom_hardware_manager import PhantomHardwareManager

        mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
        mgr._cached_cli_path = "/usr/local/bin/betterdisplaycli"
        mgr._cli_ready = True  # BetterDisplay is answering (phantom_hardware_manager._ensure_cli_ready)
        mgr.ghost_display_name = "JARVIS_GHOST"
        mgr._ghost_display_info = _ghost(mgr)

        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout, mock_proc.stderr = (b"resolution: 1024x576\nconnected: false\n", b"")

        with patch("backend.core.bounded_subprocess.run_bounded", return_value=mock_proc):
            mode = await mgr.get_current_mode_async()
            assert mode["resolution"] == "1024x576"
            assert mode["connected"] is False
            assert "raw_output" in mode


class TestEveryCommandNamesTheGhost:
    """2026-11-16: ``set -virtualScreenName=JARVIS GHOST -resolution=1920x1080
    -hiDPI=off`` changed the user's built-in screen to 1920x1200 at 1x --
    ``-virtualScreenName`` is a property to set, not a selector, so the
    command named no display and BetterDisplay chose one."""

    @pytest.mark.asyncio
    async def test_a_command_naming_no_display_is_refused_before_anything_runs(self, monkeypatch):
        from backend.system.phantom_hardware_manager import UntargetedDisplayCommand

        mgr = _manager(monkeypatch, FIVE_K)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()) as mock_exec:
            for argv in (("set", "-resolution=1920x1080", "-hiDPI=off"),
                         ("set", "-virtualScreenName=JARVIS GHOST", "-connected=off"),
                         ("get", "-virtualScreenName=JARVIS GHOST", "-resolution"),
                         ("discard",), ("set", "-tagID=", "-connected=on")):
                with pytest.raises(UntargetedDisplayCommand):
                    await mgr._exec(mgr._cached_cli_path, *argv, timeout=5)
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_ghost_that_cannot_be_named_is_not_acted_on(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = MagicMock(is_active=True, resolution="2560x1440", screen=None)
        mgr._probe_existing_ghost = AsyncMock(return_value=None)            # BetterDisplay lists no ghost
        mgr._stats = {"resolution_changes": 0, "disconnects": 0}
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()) as mock_exec:
            assert await mgr.set_resolution_async("1280x720") is False
            assert await mgr.disconnect_async() is False
            assert (await mgr.get_current_mode_async())["resolution"] == "unknown"
        mock_exec.assert_not_called()

    @pytest.mark.asyncio
    async def test_connecting_names_the_virtual_screen(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = _ghost(mgr, is_active=True)
        mgr._stats = {"disconnects": 0, "reconnects": 0}
        mgr.apply_display_mode_async = AsyncMock(return_value=True)
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()) as mock_exec:
            assert await mgr.disconnect_async() is True
            assert await mgr.reconnect_async() is True
        sent = [c.args[0][1:] for c in mock_exec.call_args_list]
        assert sent == [["set", f"-tagID={SCREEN_TAG}", "-connected=off"],
                        ["set", f"-tagID={SCREEN_TAG}", "-connected=on"]]

    @pytest.mark.asyncio
    async def test_reading_the_mode_names_the_display(self, monkeypatch):
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = _ghost(mgr)
        with patch("backend.core.bounded_subprocess.run_bounded",
                   return_value=_ran(out=b"on,1920x1080")) as mock_exec:
            mode = await mgr.get_current_mode_async()
        assert mock_exec.call_args.args[0][1:] == ["get", f"-tagID={DISPLAY_TAG}", "-connected", "-resolution"]
        assert mode["resolution"] == "1920x1080" and mode["connected"] is True

    @pytest.mark.asyncio
    async def test_a_refused_command_has_the_ghost_measured_again(self, monkeypatch):
        """A tag that stopped answering (the screen recreated) is not reused."""
        mgr = _manager(monkeypatch, FIVE_K)
        mgr._ghost_display_info = _ghost(mgr, is_active=True)
        mgr._stats = {"disconnects": 0}
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran(out=b"Failed.")):
            assert await mgr.disconnect_async() is False
        assert mgr._ghost_display_info.screen is None
        with patch("backend.core.bounded_subprocess.run_bounded", return_value=_ran()):
            assert await mgr.disconnect_async() is True
        mgr._probe_existing_ghost.assert_awaited()
