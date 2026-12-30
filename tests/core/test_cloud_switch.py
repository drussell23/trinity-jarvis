"""ONE switch for GCP: the policy's ``cloud.gcp.enabled`` (``backend/core/cloud_switch``).

2026-12-27: the boot said "GCP: Disabled" while another of five flags was on;
the VM manager started and importing its libraries held the loop 3.5 s.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from backend.core import cloud_switch as cs
from backend.core import env_bootstrap, policy_file

ROOT = Path(__file__).resolve().parents[2]
FLAGS = ["GCP_ENABLED", "JARVIS_SPOT_VM_ENABLED", "JARVIS_GCP_ENABLED"]
#: An environment name that switches a part of GCP on.
_GCP_FLAG = re.compile(r"""["']([A-Z][A-Z_]*(?:GCP|SPOT_VM|CLOUD_RUN)[A-Z_]*_ENABLED|GCP[A-Z_]*_ENABLED)["']""")


@pytest.fixture
def policy(monkeypatch):
    held = {"cloud": {"gcp": {"enabled": False, "flags": list(FLAGS)}}}
    monkeypatch.setattr(policy_file, "section", lambda name: held.get(name, {}))
    return held["cloud"]["gcp"]


def test_off_turns_every_listed_flag_off_whatever_the_environment_said(policy):
    environ = {"GCP_ENABLED": "true", "JARVIS_SPOT_VM_ENABLED": " TRUE ", "OTHER": "true"}
    assert cs.apply(environ) == ("GCP_ENABLED", "JARVIS_SPOT_VM_ENABLED")
    assert environ == {"GCP_ENABLED": "false", "JARVIS_SPOT_VM_ENABLED": "false",
                       "JARVIS_GCP_ENABLED": "false", "OTHER": "true"}      # a flag on by default is off too
    assert cs.apply(environ) == ()                                           # nothing left to overrule


def test_on_leaves_the_flags_to_say_which_parts_run(policy):
    policy["enabled"] = True
    environ = {"GCP_ENABLED": "true"}
    assert cs.gcp_enabled() and cs.apply(environ) == () and environ == {"GCP_ENABLED": "true"}


@pytest.mark.parametrize("value", ["true", 1, "yes", None, [], {}])
def test_only_a_plain_true_is_on(policy, value):
    policy["enabled"] = value
    assert not cs.gcp_enabled()


def test_a_policy_that_cannot_be_read_is_off(monkeypatch):
    def gone(name):
        raise OSError("no policy")
    monkeypatch.setattr(policy_file, "section", gone)
    environ = {"GCP_ENABLED": "true"}
    assert not cs.gcp_enabled() and cs.apply(environ) == () and not cs.may_switch_on("GCP_ENABLED")


def test_code_may_not_switch_a_flag_on_itself_while_gcp_is_off(policy):
    assert not cs.may_switch_on("GCP_ENABLED")
    policy["enabled"] = True
    assert cs.may_switch_on("GCP_ENABLED")


def test_loading_the_environment_applies_the_switch(policy, monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("GCP_ENABLED=true\nJARVIS_SPOT_VM_ENABLED=true\nKEPT=1\n")
    for name in FLAGS + ["KEPT"]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(env_bootstrap, "_LOADED", False)
    monkeypatch.setattr(env_bootstrap, "layers", lambda path=None: (tmp_path / ".env",))
    import os
    try:
        assert env_bootstrap.load_env_once()
        assert os.environ["KEPT"] == "1"
        assert [os.environ[name] for name in FLAGS] == ["false"] * 3
    finally:
        for name in FLAGS + ["KEPT"]:
            os.environ.pop(name, None)


# -- the shipped policy and the code ---------------------------------------------------------------------------

def _shipped():
    return yaml.safe_load((ROOT / "backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text())["cloud"]["gcp"]


def test_gcp_ships_switched_off():
    assert _shipped()["enabled"] is False


def _tracked_python():
    listed = subprocess.run(["git", "ls-files", "--", "*.py"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [ROOT / name for name in listed.stdout.split() if not name.startswith(("tests/", "docs/"))]


def test_every_flag_the_code_reads_is_one_the_switch_turns_off():
    """A sixth way to say "GCP is on" would run beside the switch: it must be listed."""
    read = set()
    for path in _tracked_python():
        try:
            read.update(_GCP_FLAG.findall(path.read_text(errors="replace")))
        except OSError:
            continue
    missing = sorted(read - set(_shipped()["flags"]))
    assert not missing, f"read by the code, not turned off by cloud.gcp.enabled: {missing}"
    assert read, "the scan found no flag at all: it is broken"


def _sets_a_flag_on(tree, flags):
    """(line, name) for each ``os.environ[<flag>] = "true"`` outside an ``if`` that asks ``may_switch_on``."""
    guarded, found = set(), []
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and "may_switch_on" in ast.dump(node.test):
            guarded.update(id(inner) for inner in ast.walk(node))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign) or id(node) in guarded:
            continue
        for target in node.targets:
            key = getattr(getattr(target, "slice", None), "value", None)
            if isinstance(target, ast.Subscript) and "environ" in ast.dump(target.value) and key in flags \
                    and str(getattr(node.value, "value", "")).lower() in ("true", "1"):
                found.append((node.lineno, key))
    return found


def test_no_code_switches_a_gcp_flag_on_without_asking_the_switch():
    flags, loose = set(_shipped()["flags"]), []
    for path in _tracked_python():
        text = path.read_text(errors="replace")
        if "environ[" not in text or not any(name in text for name in flags):
            continue
        loose += [(str(path.relative_to(ROOT)), line, name) for line, name in _sets_a_flag_on(ast.parse(text), flags)]
    assert not loose, loose


def test_the_scan_sees_a_flag_set_without_the_switch():
    bare = ast.parse('import os\nos.environ["GCP_ENABLED"] = "true"\n')
    asked = ast.parse('import os\nif cloud_switch.may_switch_on("GCP_ENABLED"):\n    os.environ["GCP_ENABLED"] = "true"\n')
    assert _sets_a_flag_on(bare, {"GCP_ENABLED"}) == [(2, "GCP_ENABLED")]
    assert _sets_a_flag_on(asked, {"GCP_ENABLED"}) == []


def test_the_kernels_gcp_cleanup_asks_the_one_switch():
    source = (ROOT / "unified_supervisor.py").read_text()
    at = source.index("async def _background_gcp_orphan_cleanup")
    before = source[at - 500:at]
    assert "cloud_switch import gcp_enabled" in before and "if _gcp_enabled():" in before
    assert "os.getenv(" not in before
