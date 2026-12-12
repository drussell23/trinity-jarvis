"""A child that must not outlive its starter is told who that is (owned_process.bound_to).

The live proof -- the real daemon leaving when its declared parent is
SIGKILLed -- is tests/audio/test_mac_audio_link.py
::test_the_daemon_leaves_when_its_declared_parent_dies.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import owned_process


def test_bound_to_declares_this_process_and_copies_rather_than_mutates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_BOUND_PROBE", "1")
    env = owned_process.bound_to()
    assert env[owned_process.PARENT_ENV] == str(os.getpid()) and env["JARVIS_BOUND_PROBE"] == "1"
    base = {"A": "b"}
    assert owned_process.bound_to(base, parent=4242) == {"A": "b", owned_process.PARENT_ENV: "4242"}
    assert base == {"A": "b"}


def test_an_inherited_declaration_is_replaced_by_this_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process started under the supervisor inherits ITS pid; a child this
    process starts must watch this process, not its grandparent."""
    monkeypatch.setenv(owned_process.PARENT_ENV, "1")
    assert owned_process.bound_to()[owned_process.PARENT_ENV] == str(os.getpid())


def test_the_supervisor_starts_the_daemon_bound_to_itself(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from backend.audio import mac_audio_daemon as mad
    from backend.core.ouroboros.cli import audio_daemon_reflex

    calls: List[Dict[str, Any]] = []

    class Proc:
        pid = 777

    def spawn(argv: List[str], **kw: Any) -> Proc:
        calls.append({"argv": argv, **kw})
        return Proc()

    monkeypatch.setattr(audio_daemon_reflex, "spawn_detached", spawn)
    binary = tmp_path / "jarvis-audiod"
    sup = mad.AudioDaemonSupervisor(binary=binary, link=object())
    assert sup._do_spawn() == 777
    (call,) = calls
    assert call["env"][owned_process.PARENT_ENV] == str(os.getpid())
    assert call["argv"] == [str(binary), "run"]
