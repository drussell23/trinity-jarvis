"""The voice-unlock LaunchAgent is a template install.sh fills in for the user
installing it; the root LaunchDaemon names no user's folder."""
from __future__ import annotations

import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENT = REPO_ROOT / "backend/voice_unlock/com.jarvis.voiceunlock.plist"
DAEMON = REPO_ROOT / "backend/voice_unlock/objc/com.jarvis.voiceunlock.plist"
INSTALL = REPO_ROOT / "backend/voice_unlock/install.sh"
PLACEHOLDERS = {"@JARVIS_PYTHON@", "@JARVIS_CHECKOUT@", "@VOICE_UNLOCK_LOG_DIR@"}


def _render(python: str, checkout: str, log_dir: str) -> str:
    """Run install.sh's own render step (its _plist_value and sed line), not a copy."""
    src = INSTALL.read_text()
    helper = re.search(r"^_plist_value\(\) \{.*\}$", src, re.M).group(0)
    render = re.search(r'^RENDERED="\$\(sed .*?"\$PLIST_SRC"\)"$', src, re.M | re.S).group(0)
    script = f'{helper}\n{render}\nprintf "%s\\n" "$RENDERED"\n'
    env = {"PATH": "/usr/bin:/bin", "PY": python, "PROJECT_ROOT": checkout,
           "VOICE_UNLOCK_DIR": str(Path(log_dir).parent), "PLIST_SRC": str(AGENT)}
    return subprocess.run(["bash", "-c", script], env=env, check=True, capture_output=True, text=True).stdout


def test_the_agent_template_names_no_one_and_has_every_placeholder() -> None:
    text = AGENT.read_text()
    assert not re.search(r"/(Users|home)/[^/@]+/", text)
    assert set(re.findall(r"@[A-Z_]+@", text)) == PLACEHOLDERS


@pytest.mark.parametrize("root", ["/opt/j", "/tmp/A&B|C<D> \\e"])
def test_install_fills_every_placeholder_and_the_values_survive(root) -> None:
    out = _render(f"{root}/venv/bin/python", f"{root}/checkout", f"{root}/data/voice_unlock/logs")
    assert not re.search(r"@[A-Z_]+@", out)
    plist = plistlib.loads(out.encode())
    assert plist["ProgramArguments"][:2] == [f"{root}/venv/bin/python",
                                            f"{root}/checkout/backend/voice_unlock/jarvis_voice_unlock.py"]
    assert plist["WorkingDirectory"] == f"{root}/checkout"
    assert plist["EnvironmentVariables"]["PYTHONPATH"] == f"{root}/checkout"
    assert plist["StandardOutPath"] == f"{root}/data/voice_unlock/logs/stdout.log"


def test_install_refuses_a_template_it_cannot_fill() -> None:
    src = INSTALL.read_text()
    assert "grep -q '@[A-Z_]*@'" in src and "not installed" in src
    assert 's|/Users/derekjrussell|' not in src, "the one-user sed rewrite is back"


@pytest.mark.skipif(not shutil.which("plutil"), reason="plutil is macOS-only")
def test_both_plists_are_valid() -> None:
    for plist in (AGENT, DAEMON):
        subprocess.run(["plutil", "-lint", str(plist)], check=True, capture_output=True)


def test_the_root_daemon_does_not_pin_a_users_state() -> None:
    """It hands its environment to the Python it starts (JARVISPythonBridge.m);
    a JARVIS_HOME here would pin every child's StateDirs to one user's folder."""
    env = plistlib.loads(DAEMON.read_bytes()).get("EnvironmentVariables", {})
    assert "JARVIS_HOME" not in env
    assert not any(re.search(r"/(Users|home)/", v) for v in env.values())
