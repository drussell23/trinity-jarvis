"""Three calls the event loop's stall dumps caught on the loop at boot are
made elsewhere now (~/Library/Logs/JARVIS/loop-stalls.log, 2026-11-17..18):

* the audio device probe forked the kernel on the loop thread (0.89 s):
  ``asyncio.create_subprocess_exec`` forks where it is called;
* a looked-up web page was parsed with bs4 on the loop (0.63 s);
* the native capture engine was constructed on the loop (0.60 s).
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def fake_daemon(tmp_path, monkeypatch):
    """A stand-in for ``jarvis-audiod``: a script that prints what the test says."""
    from backend.audio import mac_audio_daemon
    from backend.core import bounded_subprocess

    bounded_subprocess.reset_for_tests()
    binary = tmp_path / "jarvis-audiod"

    def behave(body: str) -> Path:
        binary.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        binary.chmod(binary.stat().st_mode | stat.S_IXUSR)
        return binary
    monkeypatch.setattr(mac_audio_daemon, "daemon_binary", lambda: binary)
    monkeypatch.setattr(sys, "platform", "darwin")
    spawned_on = []
    # The thread is read from ``subprocess.Popen``, which only the seam's
    # ``thread`` spawner calls: pinned to it (the native spawner's thread is
    # tested in tests/core/test_native_spawn.py).
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"prefer": "thread"} if name == "spawn" else {})
    real = subprocess.Popen

    def popen(*args, **kwargs):
        spawned_on.append(threading.current_thread() is threading.main_thread())
        return real(*args, **kwargs)
    monkeypatch.setattr(bounded_subprocess.subprocess, "Popen", popen)
    behave.spawned_on = spawned_on
    yield behave
    bounded_subprocess.reset_for_tests()


def test_the_audio_probe_is_spawned_off_the_loop_thread_and_reads_the_devices(fake_daemon):
    from backend.core import host_topology

    doc = {"inputs": [{}, {}, {}], "outputs": [{}, {}], "default_input": "MacBook Pro Microphone",
           "default_output": "MacBook Pro Speakers"}
    fake_daemon(f"echo '{json.dumps(doc)}'")
    evidence = asyncio.run(host_topology.probe_audio())       # the loop runs on the main thread here
    assert fake_daemon.spawned_on == [False]
    assert (evidence.probed, evidence.inputs, evidence.outputs) == (True, 3, 2)
    assert (evidence.default_input, evidence.default_output, evidence.source) == (
        "MacBook Pro Microphone", "MacBook Pro Speakers", "jarvis-audiod devices")


def test_an_audio_probe_that_does_not_answer_says_so(fake_daemon, monkeypatch):
    from backend.core import host_topology

    monkeypatch.setenv("JARVIS_HOST_TOPOLOGY_AUDIO_TIMEOUT_S", "0.5")
    fake_daemon("sleep 30")
    evidence = asyncio.run(host_topology.probe_audio())
    assert evidence.probed is False and "no answer" in evidence.error


def test_an_audio_probe_that_fails_says_how(fake_daemon):
    from backend.core import host_topology

    fake_daemon("exit 3")
    evidence = asyncio.run(host_topology.probe_audio())
    assert evidence.probed is False and evidence.error == "device probe exited 3"
    fake_daemon("echo 'not json'")
    evidence = asyncio.run(host_topology.probe_audio())
    assert evidence.probed is False and "JSONDecodeError" in evidence.error


def _function(path: str, name: str) -> ast.AST:
    tree = ast.parse((REPO / path).read_text(encoding="utf-8"))
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def _calls(fn: ast.AST) -> list:
    return [n for n in ast.walk(fn) if isinstance(n, ast.Call)]


def test_the_audio_probe_forks_nothing_on_the_loop():
    fn = _function("backend/core/host_topology.py", "probe_audio")
    names = {ast.unparse(c.func) for c in _calls(fn)}
    assert not {n for n in names if "create_subprocess" in n or n.endswith("Popen")}
    assert "run_bounded_async" in names


def test_a_looked_up_page_is_parsed_off_the_loop():
    fn = _function("backend/intelligence/web_research_service.py", "read_page")
    direct = [c for c in _calls(fn) if ast.unparse(c.func) == "self._extract_text"]
    offloaded = [c for c in _calls(fn) if ast.unparse(c.func) == "_call_off_loop"
                 and c.args and ast.unparse(c.args[0]) == "self._extract_text"]
    assert direct == [] and len(offloaded) == 1


def test_the_page_parser_runs_on_a_worker_thread():
    from backend.intelligence.web_research_service import WebResearchService, _call_off_loop

    where = []
    real = WebResearchService._extract_text

    def watched(html):
        where.append(threading.current_thread() is threading.main_thread())
        return real(html)

    async def go():
        return await _call_off_loop(watched, "<html><title>A page</title><body><p>Hello there.</p></body></html>")
    assert asyncio.run(go()) == ("A page", "Hello there.") and where == [False]


def test_the_capture_engine_is_built_off_the_loop():
    fn = _function("unified_supervisor.py", "_initialize_visual_pipeline")
    built_here = [c for c in _calls(fn) if ast.unparse(c.func) == "FastCaptureEngine"]
    assert built_here == []
    handed = [c for c in _calls(fn) if ast.unparse(c.func).endswith("run_in_executor")
              and len(c.args) == 2 and ast.unparse(c.args[1]) == "FastCaptureEngine"]
    assert len(handed) == 1
