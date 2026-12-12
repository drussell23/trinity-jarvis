"""No BetterDisplay CLI call is made before BetterDisplay can answer it
(2026-11-13: the boot's reads waited on an app that was not running, tripped
the breaker, and the calls made once it WAS up were refused -- reported as
"BetterDisplay CLI not found" with the CLI installed, while the ghost display
came back on its own and Notes opened on it)."""
from __future__ import annotations

import asyncio
import types

import pytest

from backend.system import phantom_hardware_manager as phm

CLI = "/opt/homebrew/bin/betterdisplaycli"


@pytest.fixture
def manager(monkeypatch, tmp_path):
    from backend.core import bounded_subprocess as bs
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_LEDGER", str(tmp_path / "breakers.json"))
    bs.reset_for_tests()
    phm.PhantomHardwareManager._instance = None
    m = phm.PhantomHardwareManager.__new__(phm.PhantomHardwareManager)
    m._initialized = False
    m.__init__()
    # The CLI is installed at CLI: what backend.core.host_tools answers (the
    # one place tools are found), and the cached path still executable.
    from backend.core import host_tools
    monkeypatch.setattr(host_tools, "find_tool", lambda name, **_: CLI if name == "betterdisplaycli" else None)
    monkeypatch.setattr(phm.os, "access", lambda path, mode: path == CLI)
    yield m
    phm.PhantomHardwareManager._instance = None
    bs.reset_for_tests()


class App:
    """BetterDisplay: running or not; answers its CLI only *after* launching."""

    def __init__(self, monkeypatch, *, running=False, answers_after=1, launchable=True):
        self.running, self.launched, self.helps, self.calls = running, 0, 0, []
        self.answers_after, self.launchable = answers_after, launchable
        from backend.core import bounded_subprocess as bs

        def run(cmd, *, timeout, text=False, key=None, breaker=True):
            self.calls.append((list(cmd), breaker))
            name = cmd[0].rsplit("/", 1)[-1]
            if name == "pgrep":
                return types.SimpleNamespace(returncode=0 if self.running else 1,
                                             stdout=b"1\n" if self.running else b"", stderr=b"")
            if name == "open":
                if not self.launchable:
                    return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"no such app")
                self.launched += 1
                self.running = True
                return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
            if cmd[1:2] == ["help"]:
                self.helps += 1
                if not self.running or self.helps <= self.answers_after:
                    return None                                   # starting: no answer yet
                return types.SimpleNamespace(returncode=0, stdout=b"BetterDisplay Version 5.2.1 - Help\n",
                                             stderr=b"")
            if not self.running:
                raise AssertionError("a CLI call reached BetterDisplay before it could answer")
            return types.SimpleNamespace(returncode=0, stdout=b"JARVIS GHOST,on,2560x1440,1440x900", stderr=b"")
        monkeypatch.setattr(bs, "run_bounded", run)
        monkeypatch.setenv("JARVIS_BETTERDISPLAY_PROBE_S", "0.2")
        monkeypatch.setenv("JARVIS_BETTERDISPLAY_READY_TIMEOUT_S", "3")


def test_an_action_launches_betterdisplay_and_waits_until_it_answers(manager, monkeypatch):
    app = App(monkeypatch, answers_after=2)
    asyncio.run(manager._exec(CLI, "set", "-tagID=153", "-connected=on", timeout=5))
    assert app.launched == 1 and app.helps == 3 and manager._cli_ready
    assert ["open", "-g", "-b", phm.betterdisplay_bundle_id()] in [c for c, _ in app.calls]
    assert all(not breaker for cmd, breaker in app.calls if cmd[1:2] == ["help"])   # probes: no breaker
    assert manager._cli_version == "BetterDisplay Version 5.2.1"


def test_a_read_never_launches_it(manager, monkeypatch):
    app = App(monkeypatch)
    manager._cached_cli_path = CLI
    mode = asyncio.run(manager.get_current_mode_async())
    assert mode["connected"] is False and app.launched == 0
    assert not [c for c, _ in app.calls if c[0] == CLI]                # nothing asked of the CLI


def test_once_answering_every_call_goes_straight_through(manager, monkeypatch):
    app = App(monkeypatch, running=True, answers_after=0)
    manager._cached_cli_path = CLI
    for _ in range(3):
        asyncio.run(manager.get_current_mode_async())
    assert app.helps == 1 and app.launched == 0


def test_an_unanswered_call_because_the_app_went_away_makes_the_next_one_ask_again(manager, monkeypatch):
    app = App(monkeypatch, running=True, answers_after=0)
    manager._cached_cli_path = CLI
    asyncio.run(manager.get_current_mode_async())
    assert manager._cli_ready is True
    from backend.core import bounded_subprocess as bs
    real = bs.run_bounded

    def gone(cmd, **k):
        if cmd[1:2] == ["get"]:
            app.running = False                       # it quit while answering
            return None
        return real(cmd, **k)
    monkeypatch.setattr(bs, "run_bounded", gone)
    asyncio.run(manager.get_current_mode_async())
    assert manager._cli_ready is False


def test_it_says_why_it_cannot_answer(manager, monkeypatch):
    App(monkeypatch, launchable=False)
    with pytest.raises(phm.BetterDisplayNotReady, match="could not be launched"):
        asyncio.run(manager._ensure_cli_ready(launch=True))
    App(monkeypatch, running=True, answers_after=10**6)
    with pytest.raises(phm.BetterDisplayNotReady, match="did not answer its command-line integration"):
        asyncio.run(manager._ensure_cli_ready(launch=True))
    from backend.core import host_tools
    monkeypatch.setattr(host_tools, "find_tool", lambda name, **_: None)
    monkeypatch.setattr(phm.os, "access", lambda path, mode: False)
    manager._cached_cli_path = None
    with pytest.raises(phm.BetterDisplayNotReady, match="not installed"):
        asyncio.run(manager._ensure_cli_ready(launch=True))


def test_an_unanswered_call_with_the_app_still_running_leaves_it_to_the_breaker(manager, monkeypatch):
    """A CLI that hangs while BetterDisplay runs is the breaker's case:
    readiness is kept, so calls are not re-probed (up to the readiness
    budget each) behind it."""
    App(monkeypatch, running=True, answers_after=0)
    manager._cached_cli_path = CLI
    asyncio.run(manager.get_current_mode_async())
    from backend.core import bounded_subprocess as bs
    real = bs.run_bounded
    monkeypatch.setattr(bs, "run_bounded", lambda cmd, **k: None if cmd[1:2] == ["get"] else real(cmd, **k))
    asyncio.run(manager.get_current_mode_async())
    assert manager._cli_ready is True


def test_tests_cannot_launch_the_real_betterdisplay():
    assert phm.betterdisplay_bundle_id() == "invalid.jarvis-tests.betterdisplay"


def test_concurrent_callers_share_one_launch(manager, monkeypatch):
    app = App(monkeypatch, answers_after=1)

    async def many():
        await asyncio.gather(*(manager._ensure_cli_ready(launch=True) for _ in range(5)))
    asyncio.run(many())
    assert app.launched == 1


def test_the_boot_reconcile_starts_betterdisplay_so_the_count_is_measured(manager, monkeypatch):
    app = App(monkeypatch)
    seen = {}

    class Rec:
        async def reconcile(self):
            seen["ready"] = manager._cli_ready
            return {"acted": False}
    manager._reconciler = Rec()
    asyncio.run(manager.reconcile_ghost_displays_async())
    assert app.launched == 1 and seen["ready"] is True


def test_installed_is_not_the_same_as_answering(manager, monkeypatch):
    """Discovery asks only whether the CLI is there; it never runs it."""
    app = App(monkeypatch)
    assert asyncio.run(manager._discover_cli_path_async()) == CLI and not app.calls


@pytest.mark.parametrize("raw, connected, resolutions", [
    ("JARVIS GHOST,on,2560x1440,1440x900", True, ["2560x1440", "1440x900"]),
    ("on,JARVIS GHOST,1440x900,2560x1440", True, ["1440x900", "2560x1440"]),     # another order
    ("JARVIS GHOST,off", False, []),
    ("connected: true\nresolution: 1920x1080", True, ["1920x1080"]),            # older versions
    ("Failed. Request timed out.", False, []),
])
def test_the_mode_answer_is_read_by_the_shape_of_each_value(raw, connected, resolutions):
    mode = phm.parse_mode(raw)
    assert mode["connected"] is connected and mode["resolutions"] == resolutions
    assert mode["resolution"] == (resolutions[0] if resolutions else "unknown")
