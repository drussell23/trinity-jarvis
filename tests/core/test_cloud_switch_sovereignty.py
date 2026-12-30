"""`cloud.gcp.enabled: false` outranks every overlay file and the shell, in every process.

2026-12-27: `.env.gcp` said GCP_ENABLED=true and JARVIS_SPOT_VM_ENABLED=true, `backend/.env`
said JARVIS_GCP_ENABLED=false; the boot printed "GCP: Disabled" and the VM manager came up.
A second road existed too: the Prime rescue loaded `.env.gcp` itself, overriding everything.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import os
import subprocess
from pathlib import Path

import pytest

from backend.core import cloud_switch as cs
from backend.core import env_bootstrap as eb
from backend.core import policy_file

ROOT = Path(__file__).resolve().parents[2]
FLAGS = ["GCP_ENABLED", "JARVIS_SPOT_VM_ENABLED", "JARVIS_GCP_ENABLED"]


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A checkout with the three layers of 2026-12-27, and a policy whose switch the test sets."""
    held = {"cloud": {"gcp": {"enabled": False, "flags": list(FLAGS)}}}
    monkeypatch.setattr(policy_file, "section", lambda name: held.get(name, {}))
    (tmp_path / "backend").mkdir()
    (tmp_path / ".env").write_text("KEPT=1\n")
    (tmp_path / "backend" / ".env").write_text("JARVIS_GCP_ENABLED=false\n")
    (tmp_path / ".env.gcp").write_text("GCP_ENABLED=true\nJARVIS_SPOT_VM_ENABLED=true\nGCP_PROJECT_ID=p\n")
    files = (tmp_path / ".env", tmp_path / "backend" / ".env", tmp_path / ".env.gcp")
    monkeypatch.setattr(eb, "layers", lambda path=None: files)
    monkeypatch.setattr(eb, "_LOADED", False)
    monkeypatch.setattr(eb, "_EXPLICIT", None)
    monkeypatch.setattr(cs, "_SAID", set(), raising=False)
    names = FLAGS + ["KEPT", "GCP_PROJECT_ID"]
    saved = {name: os.environ.pop(name, None) for name in names}
    yield held["cloud"]["gcp"]
    for name in names:
        os.environ.pop(name, None)
        if saved[name] is not None:
            os.environ[name] = saved[name]


def _warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and "GCP" in r.getMessage()]


def test_an_overlay_cannot_switch_gcp_on_and_one_warning_names_it(world, caplog, tmp_path):
    with caplog.at_level(logging.INFO):
        assert eb.load_env_once()
    assert [os.environ[name] for name in FLAGS] == ["false"] * 3
    assert os.environ["KEPT"] == "1" and os.environ["GCP_PROJECT_ID"] == "p"       # the rest of the overlay stands
    said = _warnings(caplog)
    assert len(said) == 1, said
    assert "GCP_ENABLED" in said[0] and "JARVIS_SPOT_VM_ENABLED" in said[0]
    assert str((tmp_path / ".env.gcp").resolve()) in said[0] and "cloud.gcp.enabled" in said[0]
    assert "JARVIS_GCP_ENABLED" not in said[0]                                       # it asked for off: nothing to say


def test_reading_the_files_again_changes_nothing_and_says_nothing(world, caplog):
    eb.load_env_once()
    caplog.clear()                                          # the load's one warning was its own
    with caplog.at_level(logging.INFO):
        assert eb.refresh() == ()
    assert [os.environ[name] for name in FLAGS] == ["false"] * 3 and _warnings(caplog) == []


def test_the_shell_cannot_switch_gcp_on_either(world, caplog, monkeypatch):
    monkeypatch.setenv("GCP_ENABLED", "true")
    with caplog.at_level(logging.INFO):
        eb.load_env_once()
    assert os.environ["GCP_ENABLED"] == "false"
    said = _warnings(caplog)
    assert len(said) == 1 and "the environment" in said[0]


def test_a_child_process_inherits_gcp_off(world):
    eb.load_env_once()
    seen = subprocess.run(["/usr/bin/env"], capture_output=True, text=True, check=True).stdout
    assert "GCP_ENABLED=false" in seen and "JARVIS_SPOT_VM_ENABLED=false" in seen


def test_switched_on_the_overlay_applies_as_before(world, caplog):
    world["enabled"] = True
    with caplog.at_level(logging.INFO):
        eb.load_env_once()
    assert os.environ["GCP_ENABLED"] == "true" and os.environ["JARVIS_GCP_ENABLED"] == "false"
    assert _warnings(caplog) == []


# -- no second road ------------------------------------------------------------------------------------------

def _orchestrator():
    from backend.supervisor import cross_repo_startup_orchestrator
    return cross_repo_startup_orchestrator


def test_switched_off_is_the_first_reason_no_gcp_call_is_made(world, monkeypatch):
    from backend.core import gcp_account_state
    monkeypatch.setattr(gcp_account_state, "blocked", lambda *a: (_ for _ in ()).throw(AssertionError("asked")))
    assert "cloud.gcp.enabled" in (_orchestrator()._gcp_account_refusal() or "")
    world["enabled"] = True
    monkeypatch.setattr(gcp_account_state, "blocked", lambda *a: None)
    assert _orchestrator()._gcp_account_refusal() is None


def test_the_prime_rescue_asks_for_no_vm_and_loads_no_file_while_gcp_is_off(world, monkeypatch):
    import dotenv
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: (_ for _ in ()).throw(AssertionError("a file was loaded")))
    module = _orchestrator()
    monkeypatch.setattr(module, "_active_rescue_gcp_ready", False, raising=False)
    assert asyncio.run(module.ensure_gcp_vm_ready_for_prime(timeout_seconds=1.0)) == (False, None)
    assert os.environ.get("GCP_ENABLED", "false") != "true"


def test_nothing_but_the_one_loader_reads_the_gcp_overlay():
    source = (ROOT / "backend/supervisor/cross_repo_startup_orchestrator.py").read_text()
    tree = ast.parse(source)
    rescue = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "ensure_gcp_vm_ready_for_prime")
    body = ast.get_source_segment(source, rescue)
    assert "load_dotenv" not in body and "os.environ[key" not in body
    assert not [n for n in ast.walk(rescue) if isinstance(n, ast.Constant) and n.value == ".env.gcp"]


#: Production files that still apply a dotenv file on their own. Shrinks only: the one loader is env_bootstrap.
OWN_LOADERS = {"backend/core/process_detector.py"}


def test_no_new_code_applies_a_dotenv_file_on_its_own():
    listed = subprocess.run(["git", "ls-files", "--", "backend/*.py", "unified_supervisor.py"], cwd=ROOT,
                            capture_output=True, text=True, check=True).stdout.split()
    found = set()
    for name in listed:
        base = name.rsplit("/", 1)[-1]
        if "/tests/" in name or base.startswith(("test_", "debug_")) or name == "backend/core/env_bootstrap.py":
            continue
        text = (ROOT / name).read_text(errors="replace")
        if "load_dotenv" not in text:
            continue
        if any(isinstance(n, ast.Call) and getattr(n.func, "attr", getattr(n.func, "id", "")) == "load_dotenv"
               for n in ast.walk(ast.parse(text))):
            found.add(name)
    assert found <= OWN_LOADERS, sorted(found - OWN_LOADERS)
    assert OWN_LOADERS <= found, f"no longer a loader, take it off the list: {sorted(OWN_LOADERS - found)}"


# ----------------------------------------------------- switched off, nothing of the VM manager is built
from backend.core import cloud_switch  # noqa: E402 -- this section's subject

def _built_nothing(monkeypatch):
    """The VM manager, with every step that builds something recorded."""
    import backend.core.gcp_vm_manager as vm
    built = []

    async def record(self, *_a, **_k):
        built.append("something")

    for step in ("_initialize_gcp_clients", "_initialize_integrations", "_sync_managed_vms_with_gcp"):
        monkeypatch.setattr(vm.GCPVMManager, step, record)
    monkeypatch.setattr(vm, "_gcp_vm_manager", None)
    monkeypatch.setattr(vm, "_gcp_shutdown_requested", False)
    return vm, built


def test_switched_off_the_vm_manager_is_refused_before_anything_is_built(monkeypatch):
    """Measured 2026-12-27 with cloud.gcp.enabled false: the manager built its
    API clients, a cost tracker and a Redis listener, and only THEN was
    refused -- at boot (16:23:11), and again twice at every stop."""
    vm, built = _built_nothing(monkeypatch)
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: False)
    manager = vm.GCPVMManager()
    with pytest.raises(RuntimeError, match="switched off"):
        asyncio.run(manager.initialize())
    assert built == [] and not manager.initialized
    assert "switched off" in str(manager._initialization_error)


def test_switched_off_asking_for_the_manager_safely_gets_none(monkeypatch):
    vm, built = _built_nothing(monkeypatch)
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: False)
    assert asyncio.run(vm.get_gcp_vm_manager_safe()) is None
    assert built == []


def test_switched_on_the_switch_refuses_nothing(monkeypatch):
    import backend.core.gcp_vm_manager as vm
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: True)
    monkeypatch.setattr(vm, "COMPUTE_AVAILABLE", True)
    assert vm._why_no_manager() is None
    monkeypatch.setattr(vm, "COMPUTE_AVAILABLE", False)
    assert "not installed" in str(vm._why_no_manager())
