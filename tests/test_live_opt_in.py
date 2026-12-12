"""A test that reaches the real world runs only when live tests are asked for.

The Google smoke tests were gated on ``~/.jarvis/google_credentials.json``
existing, and on the operator's Mac it exists: a comparison run could call
Gmail and Calendar for real. The real clipboard round trip was gated on
``pbcopy`` existing, and replaced the operator's clipboard. A file on disk is
not consent; ``JARVIS_LIVE_TESTS=1`` is (tests/network_guard.py).
"""
from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

from tests import network_guard

REPO = Path(__file__).resolve().parents[1]

#: The tests that reach a real outside service or the operator's own clipboard.
LIVE = (
    "tests/integration/test_live_smoke.py::TestLiveSmoke::test_draft_email_live",
    "tests/integration/test_live_smoke.py::TestLiveSmoke::test_fetch_emails_live",
    "tests/integration/test_live_smoke.py::TestLiveSmoke::test_check_calendar_live",
    "tests/integration/test_live_smoke.py::TestLiveSmoke::test_full_pipeline_check_email",
    "tests/battle_test/test_clipboard_write.py::TestRealRoundTrip::test_text_actually_lands_on_the_clipboard",
)


def _item(marked: bool) -> SimpleNamespace:
    return SimpleNamespace(get_closest_marker=lambda name: object() if marked and name == "live_service" else None)


def test_a_marked_test_is_refused_without_the_opt_in(monkeypatch):
    monkeypatch.delenv(network_guard.LIVE_ENV, raising=False)
    assert network_guard.LIVE_ENV in (network_guard.live_refusal(_item(True)) or "")
    assert network_guard.live_refusal(_item(False)) is None
    monkeypatch.setenv(network_guard.LIVE_ENV, "1")
    assert network_guard.live_refusal(_item(True)) is None


def test_no_live_test_runs_without_the_opt_in_even_with_credentials_on_disk(tmp_path):
    """Every gate but the opt-in is open: credentials exist and writes are
    allowed. Each live test must still be skipped, for the opt-in, before its
    body runs; one that is not marked is not selected and fails this too."""
    for name in ("credentials.json", "token.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in (network_guard.LIVE_ENV, "PYTEST_ADDOPTS")}
    env.update(GOOGLE_CREDENTIALS_PATH=str(tmp_path / "credentials.json"),
               GOOGLE_TOKEN_PATH=str(tmp_path / "token.json"),
               JARVIS_WORKSPACE_ALLOW_AUTONOMOUS_WRITES="true",
               # Harmless if the gate ever fails: no real clipboard, no way out.
               PATH=f"{_stand_in_clipboard(tmp_path)}{os.pathsep}{os.environ.get('PATH', '')}",
               HTTP_PROXY=_NOWHERE, HTTPS_PROXY=_NOWHERE, http_proxy=_NOWHERE, https_proxy=_NOWHERE,
               NO_PROXY="", no_proxy="")
    files = sorted({node.split("::", 1)[0] for node in LIVE})
    report = tmp_path / "report.xml"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts=", "-p", "no:randomly",
         "-m", "live_service", f"--junitxml={report}", *files],
        cwd=REPO, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    assert report.is_file(), (done.stdout + done.stderr)[-3000:]
    verdicts = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        node = case.get("classname", "").replace(".", "/") + ".py::" + case.get("name", "")
        skip = case.find("skipped")
        verdicts[node] = skip.get("message", "") if skip is not None else "RAN"
    wanted = {_junit_id(node) for node in LIVE}
    assert set(verdicts) == wanted, sorted(verdicts)
    assert all(network_guard.LIVE_ENV in why for why in verdicts.values()), verdicts


#: A proxy that answers nothing (the discard port), for every HTTP client.
_NOWHERE = "http://127.0.0.1:9"


def _stand_in_clipboard(tmp_path: Path) -> Path:
    """``pbcopy``/``pbpaste`` that touch nothing, ahead of the real ones."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("pbcopy", "pbpaste"):
        tool = bin_dir / name
        tool.write_text("#!/bin/sh\ncat >/dev/null 2>&1 || true\n", encoding="utf-8")
        tool.chmod(0o755)
    return bin_dir


def _junit_id(node: str) -> str:
    """``path.py::Class::test`` as junit names it: ``path/Class.py::test``."""
    path, *rest = node.split("::")
    return path[:-3] + "".join("/" + part for part in rest[:-1]) + ".py::" + rest[-1]
