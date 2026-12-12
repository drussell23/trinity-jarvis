"""The scripts that stored or copied the login password refuse, through
``credential_eradication``, before they ask for anything or touch the keychain.

Each one is proved safe from its source first (no keychain, prompt or process
machinery left, or a refusal ahead of it) and only then run: if a later edit
brought the old body back, the static check fails and the script is never
executed against the real keychain.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from backend.security import credential_eradication as ce

REPO_ROOT = Path(__file__).resolve().parents[2]
PY_SCRIPTS = ("update_unlock_password.py", "backend/fix_unlock_password.py", "backend/check_and_sync_password.py",
              "diagnose_unlock.py")
SHELL_SCRIPTS = ("backend/voice_unlock/enable_screen_unlock.sh", "run_unlock_test.sh")
#: Nothing a refusing script needs; everything the old bodies used.
FORBIDDEN_IMPORTS = {"getpass", "subprocess", "keyring", "macos_keychain_unlock", "ctypes"}


def _run(argv):
    return subprocess.run(argv, cwd=REPO_ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=60, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})


def test_both_copies_of_the_login_password_are_registered() -> None:
    coords = {c.coordinates for c in ce.eradicated_credentials()}
    assert ("com.jarvis.voiceunlock", "unlock_token") in coords
    assert ("JARVIS_Screen_Unlock", "jarvis_user") in coords


def test_refuse_says_why_once_and_returns_the_refusal_code(capsys) -> None:
    assert ce.refuse("some.script") == ce.REFUSED_EXIT
    err = capsys.readouterr().err
    assert err.count(ce.ERADICATION_NOTICE) == 1 and "some.script" in err


def test_the_command_line_refusal_runs_on_the_standard_library_alone() -> None:
    result = _run([sys.executable, "-I", "backend/security/credential_eradication.py", "refuse", "x.sh"])
    assert result.returncode == ce.REFUSED_EXIT
    assert result.stderr.count(ce.ERADICATION_NOTICE) == 1


@pytest.mark.parametrize("rel", PY_SCRIPTS)
def test_a_python_script_holds_nothing_but_its_refusal_and_refuses(rel) -> None:
    tree = ast.parse((REPO_ROOT / rel).read_text())
    imported = {(a.name if isinstance(n, ast.Import) else (n.module or "")).split(".")[0]
                for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    assert not imported & FORBIDDEN_IMPORTS, f"{rel} imports {imported & FORBIDDEN_IMPORTS}"
    calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert "refuse" in calls and not {"input", "eval", "exec"} & calls
    # Proved inert above; now run it.
    result = _run([sys.executable, rel])
    assert result.returncode == ce.REFUSED_EXIT, result.stderr
    assert ce.ERADICATION_NOTICE in result.stderr and rel in result.stderr


@pytest.mark.parametrize("rel", SHELL_SCRIPTS)
def test_a_shell_script_refuses_before_anything_else(rel) -> None:
    lines = [ln.strip() for ln in (REPO_ROOT / rel).read_text().splitlines()]
    code = [ln for ln in lines if ln and not ln.startswith("#")]
    assert code[0].startswith("python3 -I ") and "credential_eradication.py" in code[0] and code[0].endswith("\\")
    assert code[1] == f"refuse {rel}"
    assert code[2] == "exit 3", "the refusal must end the script whatever the python call did"
    # Proved: nothing after `exit 3` runs. Now run it.
    result = _run(["bash", rel])
    assert result.returncode == 3
    assert ce.ERADICATION_NOTICE in result.stderr and "Mac password" not in result.stdout
