"""The loading page leaves for the main app only when the app answers.

2026-11-10, operator's screen: Chrome on
``localhost:3000/?jarvis_ready=1&backend_port=8010`` -- ERR_CONNECTION_REFUSED,
on every boot. The kernel runs API-only by default (JARVIS_FRONTEND_AUTOLAUNCH
off) and says so in its completion broadcast; the page's supervisor-verified
fast path took "frontend optional" for "frontend ready" and navigated without
asking, and its API-only handling sat below that path, unreachable.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAGE = REPO / "frontend" / "public" / "loading-manager.js"
HARNESS = Path(__file__).with_name("loading_page_handover.harness.js")
APP = "http://localhost:3000"


@pytest.fixture(scope="module")
def outcomes():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run([node, str(HARNESS)], capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr[-2000:]
    return json.loads(run.stdout)


# -- the real page, driven through each completion path ---------------------------------

@pytest.mark.parametrize("case", [
    "api_only_declared",            # the kernel's broadcast on a default boot
    "optional_app_down",            # "optional" is not "present"
    "frontend_failed",
    "quick_optional_app_down",      # the polling path verified only the backend WebSocket
])
def test_it_never_leaves_for_an_app_that_is_not_answering(outcomes, case):
    got = outcomes[case]
    assert got["navigations"] == [], got
    assert "JARVIS is online" in got["message"] and "8010/health" in got["message"]
    assert got["subtitle"] == "SYSTEM READY"


def test_a_declared_api_only_boot_is_not_reported_as_a_failure(outcomes):
    assert "API-only mode" in outcomes["api_only_declared"]["message"]
    assert "unavailable" not in outcomes["api_only_declared"]["message"]
    assert "frontend unavailable" in outcomes["frontend_failed"]["message"]


@pytest.mark.parametrize("case", ["optional_app_up", "required_app_up", "api_only_app_up", "quick_app_up"])
def test_it_hands_over_when_the_app_answers(outcomes, case):
    (url,) = outcomes[case]["navigations"]
    assert url.startswith(APP + "?jarvis_ready=1&backend_port=8010")


def test_an_expected_app_that_is_not_up_yet_is_waited_for_not_abandoned(outcomes):
    got = outcomes["quick_required_app_down"]
    assert got["navigations"] == [] and got["retrying"] is True


def test_the_destination_the_kernel_names_is_the_one_probed_and_opened(outcomes):
    got = outcomes["kernel_redirect_url"]
    assert got["probedApp"] and got["navigations"][0].startswith(APP + "/app?jarvis_ready=1")


# -- one way out --------------------------------------------------------------------------

def _method_of(source: str, offset: int) -> str:
    """The method a character offset falls in (4-space-indented class members)."""
    heads = [m for m in re.finditer(r"(?m)^    (?:async )?(\w+)\(.*\) \{$", source) if m.start() < offset]
    return heads[-1].group(1) if heads else ""


def test_every_navigation_to_the_app_goes_through_the_one_gate():
    source = PAGE.read_text()
    where = {}
    for m in re.finditer(r"window\.location\.href\s*=\s*(\w+)", source):
        where.setdefault(_method_of(source, m.start()), []).append(m.group(1))
    assert where == {
        "_leaveForApp": ["finalUrl"],                       # the gate: probes, then navigates
        "playEpicCompletionAnimation": ["redirectUrl"],     # after the full verification flow
        "showBackendFallbackButton": ["backendUrl"],        # the operator's own click, to the backend
    }, where
    gate = source[source.index("    async _leaveForApp("):source.index("    _isApiOnlyCompletion(")]
    assert gate.index("checkFrontendReady(redirectUrl)") < gate.index("window.location.href")


# -- the kernel's side of the handoff ------------------------------------------------------

def test_the_kernel_reports_a_declared_api_only_boot_as_a_mode_not_a_failure():
    source = (REPO / "unified_supervisor.py").read_text()
    block = source[source.index('message="JARVIS startup complete (API-only mode)"'):]
    block = block[:block.index("# v278.1: JARVIS_STARTUP_COMPLETE deferred")]
    assert '"frontend_failed": not _frontend_declared_off' in block and '"api_only": True' in block
    warning = block[block.index("if not _frontend_declared_off:"):]
    assert "SupervisorEventType.WARNING" in warning          # still a warning when it SHOULD have started


def test_the_banner_names_the_frontend_only_when_the_kernel_runs_it():
    source = (REPO / "unified_supervisor.py").read_text()
    tree = ast.parse(source)
    banner = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "_print_completion_banner")
    text = ast.unparse(banner)
    assert "frontend_live = self._frontend_process is not None and self._frontend_process.returncode is None" in text
    # No unconditional frontend link is left in the banner: the one there is
    # sits under the check.
    assert text.count("JARVIS_FRONTEND_PORT") == 1
    assert text.index("if frontend_live:") < text.index("JARVIS_FRONTEND_PORT")
