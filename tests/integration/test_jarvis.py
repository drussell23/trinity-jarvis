"""The backend serves: it starts, answers ``/health`` and ``/docs``, and stops.

This file used to be a script named like a test. It started
``uvicorn backend.main:app --port 8000`` when it was IMPORTED and then waited on
it forever, so every collection -- ``--collect-only`` included -- left one
server behind. On 2026-11-27 three of them, the oldest 31 hours old, held
:8000 through a live boot (tests/desktop_guard.py now fails any test module
that starts a process when it is imported).

Now the server is a fixture's, and it cannot outlive the test:

* it listens on a port the OS picks (``--port 0``), read back from the OS --
  never a port someone else may hold;
* it runs in a session of its own under ``tethered_run``, told who its owner is
  (``owned_process.bound_to``): a pytest that is SIGKILLed still takes it down;
* teardown ends its whole process tree, waiting on its exit, not a sleep.

Booting the backend is the whole JARVIS backend (models, native bridges), so
it runs only when live tests are asked for (``JARVIS_LIVE_TESTS=1``,
tests/network_guard.py's switch).
"""
from __future__ import annotations

import os
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Iterator, Optional

import pytest

from tests.network_guard import LIVE_ENV

ROOT = Path(__file__).resolve().parents[2]

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(os.environ.get(LIVE_ENV, "").strip().lower() not in ("1", "true", "yes"),
                       reason=f"boots the whole backend; set {LIVE_ENV}=1 to run it"),
]


def _ready_budget_s() -> float:
    try:
        return max(float(os.environ.get("JARVIS_TEST_BACKEND_READY_S", "180")), 1.0)
    except ValueError:
        return 180.0


def _listening_port(pid: int) -> Optional[int]:
    """The TCP port the process tree under *pid* listens on, asked of the OS
    for these processes only (a machine-wide connection scan needs root on
    macOS)."""
    import psutil
    try:
        root = psutil.Process(pid)
        tree = [root] + root.children(recursive=True)
    except psutil.Error:
        return None
    for proc in tree:
        try:
            for conn in proc.net_connections(kind="tcp"):
                if conn.status == psutil.CONN_LISTEN and conn.laddr:
                    return int(conn.laddr.port)
        except psutil.Error:
            continue
    return None


@pytest.fixture
def backend(tmp_path: Path) -> Iterator[str]:
    from backend.core import adaptive_poll, owned_process, tethered_run
    from backend.core.process_identity import kill_process_tree

    log = (tmp_path / "backend.log").open("wb")
    argv = tethered_run.command([sys.executable, "-m", "uvicorn", "backend.main:app",
                                 "--host", "127.0.0.1", "--port", "0"])
    proc = subprocess.Popen(argv, cwd=str(ROOT), env=owned_process.bound_to(), stdin=subprocess.DEVNULL,
                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        def answering() -> Optional[str]:
            if proc.poll() is not None:
                raise AssertionError(f"the backend exited ({proc.returncode}) before it served:\n"
                                     + (tmp_path / "backend.log").read_text(errors="replace")[-4000:])
            port = _listening_port(proc.pid)
            if port is None:
                return None
            base = f"http://127.0.0.1:{port}"
            try:
                with urllib.request.urlopen(base + "/health", timeout=5) as reply:
                    return base if reply.status < 500 else None
            except OSError:
                return None

        base = adaptive_poll.until_sync(answering, budget_s=_ready_budget_s(), first_pause_s=0.1, max_pause_s=2.0)
        assert base, f"the backend did not serve within {_ready_budget_s():.0f}s"
        yield base
    finally:
        kill_process_tree(proc.pid)
        try:
            proc.wait(timeout=30)
        finally:
            log.close()


def _get(url: str) -> int:
    with urllib.request.urlopen(url, timeout=10) as reply:
        return reply.status


def test_the_backend_answers_health(backend: str) -> None:
    assert _get(backend + "/health") == 200


def test_the_backend_serves_its_api_docs(backend: str) -> None:
    assert _get(backend + "/docs") == 200
