"""The cockpit finds the organism of its checkout from anywhere, and the window JARVIS opens outlives a yield.

Audit 2026-12-01:
* the attach socket was relative to the CALLER's folder: ``ov`` typed from the
  home folder probed ``~/.jarvis/...``, found nothing, and either reported a
  live organism "never served" or booted a second one beside it;
* the window JARVIS opens ran a bare ``ov``: it could cold-boot a second
  organism, apart from the kernel's, and when the kernel's yielded it said
  "organism went away" and ended -- a dead window per yield, and a second
  window at the resume. ``ov_cockpit.reconnect_grace_s`` was read nowhere.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import sys
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import ov_cockpit, ov_sibling
from backend.core.ouroboros.battle_test import cockpit_attach
from backend.core.ouroboros.cli import ov, thin_client


# ------------------------------------------------------------------ one socket per checkout
@pytest.mark.parametrize("folder", ["/", "/tmp", str(Path.home())])
def test_the_socket_is_the_checkouts_from_any_folder(monkeypatch, folder):
    monkeypatch.delenv("JARVIS_ATTACH_IPC_SOCKET", raising=False)
    monkeypatch.chdir(folder)
    path = cockpit_attach.attach_socket_path()
    assert path.is_absolute() and path == thin_client.repo_root() / ".jarvis" / "cockpit_attach.sock"


@pytest.mark.parametrize("raw,expected", [
    ("/run/ov.sock", Path("/run/ov.sock")),                                   # absolute: as given
    ("var/ov.sock", None),                                                    # relative: under the checkout
    ("   ", None),                                                            # blank: the default
])
def test_a_named_socket_is_absolute_too(monkeypatch, raw, expected):
    monkeypatch.setenv("JARVIS_ATTACH_IPC_SOCKET", raw)
    monkeypatch.chdir("/tmp")
    path = cockpit_attach.attach_socket_path()
    root = thin_client.repo_root()
    want = expected if expected is not None else (root / "var" / "ov.sock" if raw.strip() else
                                                  root / ".jarvis" / "cockpit_attach.sock")
    assert path == want


def test_a_home_relative_socket_is_expanded(monkeypatch):
    monkeypatch.setenv("JARVIS_ATTACH_IPC_SOCKET", "~/ov.sock")
    assert cockpit_attach.attach_socket_path() == Path.home() / "ov.sock"


def test_the_kernel_and_the_cockpit_name_one_socket(monkeypatch):
    monkeypatch.delenv("JARVIS_ATTACH_IPC_SOCKET", raising=False)
    assert ov_sibling.OvSibling._socket() == cockpit_attach.attach_socket_path()


def test_the_socket_lives_where_the_organisms_single_flight_lock_does(monkeypatch):
    from backend.core.ouroboros.battle_test.singleton_lock import default_lock_path
    monkeypatch.delenv("JARVIS_ATTACH_IPC_SOCKET", raising=False)
    root = thin_client.repo_root()
    assert cockpit_attach.attach_socket_path().parent == default_lock_path(root).parent


# ------------------------------------------------------------------ the window JARVIS opens
def test_the_window_attaches_never_starts_and_waits_out_a_yield():
    assert ov_cockpit.command() == [sys.executable, "-m", "backend.core.ouroboros.cli.ov", "attach", "--reconnect"]


def test_ov_attach_carries_its_reconnect_word(monkeypatch):
    seen: List[Any] = []
    monkeypatch.setattr(ov, "run_attach", lambda console, reconnect=False: seen.append(reconnect) or 0)
    monkeypatch.setattr(ov, "apply_arming", lambda inv, environ=None: None)
    ov.main(["attach", "--reconnect"])
    ov.main(["attach"])
    assert seen == [True, False]


class Console:
    def __init__(self) -> None:
        self.lines: List[str] = []

    def print(self, text="", **kw) -> None:
        self.lines.append(str(text))


@pytest.fixture
def attach(monkeypatch):
    sessions: List[int] = []
    served: List[Any] = []

    def run(outcomes: List[int], back: List[bool], grace: Any = 20.0):
        monkeypatch.setattr(ov, "_attach_once", lambda console: sessions.append(1) or outcomes.pop(0))
        monkeypatch.setattr(ov, "_reconnect_grace_s", lambda: grace)

        async def await_socket(path, *, deadline_s=None, **kw):
            served.append((Path(path), deadline_s))
            return back.pop(0)
        monkeypatch.setattr(thin_client, "await_socket", await_socket)
        return sessions, served
    return run


def test_when_the_organism_comes_back_the_window_attaches_again(attach):
    sessions, served = attach([ov._WENT_AWAY, ov._WENT_AWAY, 0], [True, True])
    console = Console()
    assert ov.run_attach(console, reconnect=True) == 0
    assert len(sessions) == 3 and [d for _, d in served] == [20.0, 20.0]
    assert served[0][0] == cockpit_attach.attach_socket_path()
    assert "⎿ it is back — attaching again" in console.lines and "⎿ waiting up to 20 s for it to come back" in console.lines


def test_when_it_does_not_come_back_in_time_the_window_says_so(attach):
    sessions, served = attach([ov._WENT_AWAY], [False])
    console = Console()
    assert ov.run_attach(console, reconnect=True) == 0
    assert len(sessions) == 1 and console.lines[-1] == "⎿ it did not come back — detached"


def test_without_reconnect_or_its_policy_the_window_waits_for_nothing(attach):
    sessions, served = attach([ov._WENT_AWAY], [])
    assert ov.run_attach(Console(), reconnect=False) == 0 and served == []
    sessions, served = attach([ov._WENT_AWAY], [], grace=None)
    assert ov.run_attach(Console(), reconnect=True) == 0 and served == []


def test_a_session_that_ends_at_the_operators_word_or_fails_is_not_retried(attach):
    sessions, served = attach([0], [])
    assert ov.run_attach(Console(), reconnect=True) == 0 and served == []
    sessions, served = attach([1], [])
    assert ov.run_attach(Console(), reconnect=True) == 1 and served == []


def test_the_grace_is_the_cockpit_policys(monkeypatch):
    monkeypatch.setattr(ov_cockpit, "policy", lambda: {"reconnect_grace_s": 7.5})
    assert ov._reconnect_grace_s() == 7.5
    monkeypatch.setattr(ov_cockpit, "policy", lambda: None)
    assert ov._reconnect_grace_s() is None
    monkeypatch.setattr(ov_cockpit, "policy", lambda: (_ for _ in ()).throw(RuntimeError("no")))
    assert ov._reconnect_grace_s() is None


def test_a_session_tells_an_organism_going_away_from_the_operator_detaching():
    source = inspect.getsource(ov._attach_once)
    gone = source.index('"⎿ organism went away — detached"')
    assert "went_away = True" in source[gone:gone + 300]
    assert "return _WENT_AWAY if went_away else 0" in source and "went_away = False" in source
