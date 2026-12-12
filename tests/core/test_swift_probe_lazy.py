"""Whether a Swift toolchain is here is asked when something needs to know --
never when ``swift_bridge.python_bridge`` is imported.

2026-11-30: the module ran ``swift --version`` (no time limit) at import, so
importing the voice or vision command handler started the toolchain and
waited on it; the test suite's desktop guard refused
``tests/test_vision_command_handler.py`` at collection for it. No toolchain
runs here: the bounded runner is replaced by a recorder.
"""
from __future__ import annotations

import importlib
import subprocess
from typing import Any, List

import pytest

from backend.core import bounded_subprocess as bs


@pytest.fixture
def bridge(monkeypatch):
    """A fresh module (its cache empty), with every probe recorded, never run."""
    calls: List[dict] = []
    answer = {"done": subprocess.CompletedProcess(["swift"], 0, b"Swift 6", b"")}

    def run(cmd, *, timeout, key=None, **_kw):
        calls.append({"cmd": list(cmd), "timeout": timeout, "key": key})
        if isinstance(answer["done"], BaseException):
            raise answer["done"]
        return answer["done"]
    monkeypatch.setattr(bs, "run_bounded", run)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/swift" if name == "swift" else None)
    import backend.swift_bridge.python_bridge as pb
    pb = importlib.reload(pb)
    pb.calls, pb.answer = calls, answer
    yield pb
    pb.swift_available.cache_clear()


def test_importing_the_bridge_runs_nothing(bridge):
    assert bridge.calls == [] and bridge.swift_available.cache_info().currsize == 0


def test_it_is_asked_once_and_remembered(bridge):
    assert bridge.swift_available() is True and bridge.swift_available() is True
    assert [c["cmd"] for c in bridge.calls] == [["/usr/bin/swift", "--version"]]
    assert bridge.calls[0]["key"] == "swift:version"


@pytest.mark.parametrize("done", [
    subprocess.CompletedProcess(["swift"], 1, b"", b"no"),     # it answered: not usable
    None,                                                     # it never answered in its time
    RuntimeError("could not run"),                            # it could not be run at all
])
def test_anything_short_of_an_answer_is_not_here(bridge, done):
    bridge.answer["done"] = done
    assert bridge.swift_available() is False


def test_no_swift_on_the_path_starts_nothing(bridge, monkeypatch):
    monkeypatch.setattr(bridge.shutil, "which", lambda name: None)
    assert bridge.swift_available() is False and bridge.calls == []


@pytest.mark.parametrize("raw, budget", [("", 15.0), ("3", 3.0), ("0.1", 0.5), ("soon", 15.0)])
def test_the_probe_is_bounded_by_its_setting(bridge, monkeypatch, raw, budget):
    monkeypatch.setenv("JARVIS_SWIFT_PROBE_TIMEOUT_S", raw)
    bridge.swift_available()
    assert bridge.calls[0]["timeout"] == budget


def test_the_old_name_reads_the_answer_when_it_is_read(bridge):
    assert bridge.calls == []
    assert bridge.SWIFT_AVAILABLE is True and len(bridge.calls) == 1
    with pytest.raises(AttributeError):
        bridge.NOT_A_NAME  # noqa: B018 -- the attribute read is the test


def test_the_classifier_and_the_router_ask_the_function(bridge):
    import inspect
    source = inspect.getsource(bridge)
    assert "SWIFT_AVAILABLE = " not in source
    assert source.count("swift_available()") >= 3


def test_the_swift_build_is_refused_without_a_toolchain_and_run_with_one(bridge, monkeypatch, tmp_path):
    ran: List[list] = []
    monkeypatch.setattr(bridge.subprocess, "run", lambda cmd, **kw: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    classifier = object.__new__(bridge.SwiftCommandClassifier)
    classifier.swift_bridge_dir = tmp_path
    bridge.answer["done"] = None
    with pytest.raises(RuntimeError, match="Swift not available"):
        classifier._build_swift_package()
    assert ran == []
    bridge.swift_available.cache_clear()
    bridge.answer["done"] = subprocess.CompletedProcess(["swift"], 0, b"", b"")
    classifier._build_swift_package()
    assert ran == [["swift", "build", "-c", "release"]]


def test_the_router_uses_swift_only_when_it_is_here(bridge, monkeypatch):
    class Stub:
        pass
    monkeypatch.setattr(bridge, "SwiftCommandClassifier", Stub)
    assert isinstance(bridge.IntelligentCommandRouter().classifier, Stub)
    bridge.swift_available.cache_clear()
    bridge.answer["done"] = None
    assert not isinstance(bridge.IntelligentCommandRouter().classifier, Stub)
