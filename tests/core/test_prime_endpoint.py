"""Where the Mind (J-Prime) is has one answer, shared by every client.

Boot of 2026-11-11 with ``JARVIS_PRIME_URL=http://localhost:11434``:
``prime_client`` dialled 11434 (serving) while ``mind_client`` and
``unified_model_serving`` each resolved the address their own way and dialled
localhost:8000 (nothing there) -- "Mind connected" and "No Prime model
available - using Claude-only mode" in the same log.
"""
from __future__ import annotations

import ast
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from backend.core import prime_endpoint as pe

REPO = Path(__file__).resolve().parents[2]
NAMES = ("JARVIS_PRIME_URL", "JARVIS_PRIME_API_URL", "JARVIS_INVINCIBLE_NODE_IP",
         "JARVIS_INVINCIBLE_NODE_PORT", "JARVIS_PRIME_HOST", "JARVIS_PRIME_PORT",
         "JARVIS_LOCAL_MODEL_BASE_URL")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in NAMES:
        monkeypatch.delenv(name, raising=False)


def _with(monkeypatch, **env):
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return pe.prime_base_url()


# -- the resolution ---------------------------------------------------------------------

def test_nothing_set_is_jprimes_own_port_on_this_host():
    assert pe.prime_base_url() == f"http://localhost:{pe.JPRIME_PORT}"


@pytest.mark.parametrize("env, expected", [
    ({"JARVIS_PRIME_URL": "http://localhost:11434"}, "http://localhost:11434"),
    ({"JARVIS_PRIME_API_URL": "http://10.0.0.5:9000"}, "http://10.0.0.5:9000"),
    ({"JARVIS_PRIME_HOST": "gpu-host", "JARVIS_PRIME_PORT": "8000"}, "http://gpu-host:8000"),
    ({"JARVIS_INVINCIBLE_NODE_IP": "34.1.2.3", "JARVIS_INVINCIBLE_NODE_PORT": "8000"}, "http://34.1.2.3:8000"),
    ({"JARVIS_LOCAL_MODEL_BASE_URL": "http://127.0.0.1:11434"}, "http://127.0.0.1:11434"),
])
def test_each_historical_name_is_honoured(monkeypatch, env, expected):
    assert _with(monkeypatch, **env) == expected


def test_precedence_the_propagated_url_wins_then_host_port_then_the_local_lane(monkeypatch):
    env = {"JARVIS_LOCAL_MODEL_BASE_URL": "http://127.0.0.1:11434"}
    assert _with(monkeypatch, **env) == "http://127.0.0.1:11434"
    env.update(JARVIS_PRIME_HOST="gpu-host", JARVIS_PRIME_PORT="8001")
    assert _with(monkeypatch, **env) == "http://gpu-host:8001"
    env.update(JARVIS_INVINCIBLE_NODE_IP="34.1.2.3")
    assert _with(monkeypatch, **env) == "http://34.1.2.3:8001"       # the node the supervisor started
    env.update(JARVIS_PRIME_API_URL="http://10.0.0.5:9000")
    assert _with(monkeypatch, **env) == "http://10.0.0.5:9000"
    env.update(JARVIS_PRIME_URL="http://localhost:8000")
    assert _with(monkeypatch, **env) == "http://localhost:8000"


def test_https_only_from_the_url_that_supplied_the_host(monkeypatch):
    assert _with(monkeypatch, JARVIS_PRIME_URL="https://prime.a.run.app", JARVIS_PRIME_PORT="8443") \
        == "https://prime.a.run.app:8443"
    monkeypatch.delenv("JARVIS_PRIME_URL")
    # A bare host carries no scheme: another variable's https is not borrowed.
    assert _with(monkeypatch, JARVIS_PRIME_HOST="gpu-host", JARVIS_LOCAL_MODEL_BASE_URL="https://x:11434") \
        == "http://gpu-host:8443"


@pytest.mark.parametrize("bad", ["http://localhost:80", "localhost:notaport", "http://localhost:99999"])
def test_an_unusable_port_falls_through_and_never_raises(monkeypatch, bad):
    assert _with(monkeypatch, JARVIS_PRIME_URL=bad) == f"http://localhost:{pe.JPRIME_PORT}"


def test_it_names_its_source_and_whether_anything_is_declared(monkeypatch):
    assert pe.prime_source() == "default" and pe.prime_configured() is False
    monkeypatch.setenv("JARVIS_PRIME_HOST", "localhost")            # restates the default
    assert pe.prime_source() == "JARVIS_PRIME_HOST" and pe.prime_configured() is False
    monkeypatch.setenv("JARVIS_PRIME_HOST", "gpu-host")
    assert pe.prime_source() == "JARVIS_PRIME_HOST" and pe.prime_configured() is True
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://localhost:11434")
    assert pe.prime_source() == "JARVIS_PRIME_URL"


def test_it_is_read_at_call_time(monkeypatch):
    """The supervisor sets these while it runs (a cloud node coming up)."""
    assert pe.prime_port() == pe.JPRIME_PORT
    monkeypatch.setenv("JARVIS_PRIME_URL", "http://34.1.2.3:8001")
    assert (pe.prime_host(), pe.prime_port()) == ("34.1.2.3", 8001)


# -- every client asks it -------------------------------------------------------------------

def test_the_three_clients_agree():
    probe = textwrap.dedent('''
        import os, sys
        sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "backend")]
        from backend.core.mind_client import MindClient
        from backend.core.prime_client import PrimeClientConfig
        from backend.intelligence import unified_model_serving as serving
        c = PrimeClientConfig()
        print("AGREE", MindClient()._base_url, f"http://{c.prime_host}:{c.prime_port}", serving.PRIME_API_URL)
    ''')
    env = {k: v for k, v in os.environ.items() if k not in NAMES}
    env["JARVIS_PRIME_URL"] = "http://localhost:11434"
    out = subprocess.run([sys.executable, "-c", probe], cwd=REPO, env=env, capture_output=True, text=True, timeout=300)
    line = next((l for l in out.stdout.splitlines() if l.startswith("AGREE")), "")
    assert line.split()[1:] == ["http://localhost:11434"] * 3, out.stdout[-400:] + out.stderr[-800:]


@pytest.mark.parametrize("path", ["backend/core/mind_client.py", "backend/intelligence/unified_model_serving.py",
                                  "backend/core/prime_client.py"])
def test_no_client_resolves_the_address_itself(path):
    """No JARVIS_PRIME_HOST / _PORT / _API_URL read, and no localhost:8000
    literal, outside the authority."""
    tree = ast.parse((REPO / path).read_text())
    own = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in ("JARVIS_PRIME_HOST", "JARVIS_PRIME_PORT", "JARVIS_PRIME_API_URL") \
                    or node.value == "http://localhost:8000":
                own.append((node.lineno, node.value))
    assert own == [], own
