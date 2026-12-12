"""The boot of 2026-11-10: each error it printed, as a test of its cause.

* a GCP project with billing disabled was asked again and again, and its 403
  was reported as a missing permission;
* ``gcp_vm_manager`` was loaded under two names, so every error came twice;
* the ECAPA recovery announced "voice unlock will NOT work" while the local
  engine was loaded, because a gate on LOADING it refused;
* the start-up voice was skipped: ``say`` was asked for little-endian PCM in
  an AIFF file;
* the awareness engine died on ``import pyautogui``, a removed dependency;
* every recorded turn built a new SentenceTransformer on the event loop.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import logging
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]

BILLING_403 = ("403 GET https://compute.googleapis.com/compute/v1/projects/p/global/firewalls/x: "
               "This API method requires billing to be enabled. Please enable billing on project #p "
               "by visiting https://console.developers.google.com/billing/enable?project=p")


@pytest.fixture
def account():
    from backend.core import gcp_account_state as state

    state.reset()
    yield state
    state.reset()


# -- the account's state ----------------------------------------------------

def test_a_billing_refusal_is_recognised_from_its_message_or_its_reason(account):
    assert account.classify(Exception(BILLING_403)) == account.BILLING_DISABLED
    assert account.classify(SimpleNamespace(reason="BILLING_DISABLED")) == account.BILLING_DISABLED
    assert account.classify(SimpleNamespace(errors=[{"reason": "billingNotEnabled"}])) == account.BILLING_DISABLED


def test_an_error_about_the_call_itself_is_not_an_account_state(account):
    for text in ("403 Required 'compute.firewalls.get' permission for 'projects/p/global/firewalls/x'",
                 "404 The resource 'projects/p/global/firewalls/x' was not found",
                 "Quota 'CPUS' exceeded. Limit: 8.0 in region us-central1", "Connection reset by peer"):
        assert account.classify(Exception(text)) is None
        assert account.note(Exception(text)) is None
    assert account.blocked() is None


def test_it_is_said_once_and_then_answers_callers_without_asking_google(account, caplog):
    with caplog.at_level(logging.WARNING, logger=account.logger.name):
        for _ in range(6):
            assert account.note(Exception(BILLING_403), source="the firewall rule check") == account.BILLING_DISABLED
    said = [r for r in caplog.records if "billing is disabled" in r.getMessage()]
    assert len(said) == 1 and "the firewall rule check" in said[0].getMessage()
    assert account.blocked() == account.BILLING_DISABLED
    assert account.blocked() == account.BILLING_DISABLED
    status = account.status()
    assert status["blocked"] and status["calls_skipped"] == 2 and status["reason"] == account.BILLING_DISABLED


def test_the_record_lapses_so_restored_billing_is_found_without_a_restart(account, monkeypatch):
    monkeypatch.setenv("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S", "0.05")
    account.note(Exception(BILLING_403))
    assert account.blocked() == account.BILLING_DISABLED
    import time

    time.sleep(0.08)
    assert account.blocked() is None and account.status() == {"blocked": False}


def test_a_call_that_succeeds_clears_it(account):
    account.note(Exception(BILLING_403))
    account.clear()
    assert account.blocked() is None


@pytest.mark.parametrize("raw", ["", "nonsense", "0", "-3"])
def test_a_ttl_that_is_not_a_positive_number_is_the_default(account, monkeypatch, raw):
    monkeypatch.setenv("JARVIS_GCP_ACCOUNT_BLOCK_TTL_S", raw)
    assert account.block_ttl_s() == 900.0


def test_the_ttl_flag_is_registered():
    seed = (REPO / "backend/core/ouroboros/governance/flag_registry_seed.py").read_text()
    assert 'name="JARVIS_GCP_ACCOUNT_BLOCK_TTL_S"' in seed


# -- the VM manager asks the account first, under one identity ----------------

def _functions(path: Path):
    tree = ast.parse(path.read_text())
    return {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}


def test_every_gcp_entry_point_that_failed_at_boot_asks_the_account_first():
    fns = _functions(REPO / "backend/core/gcp_vm_manager.py")
    for name in ("_ensure_firewall_rule", "_sync_managed_vms_with_gcp", "cleanup_orphaned_gcp_instances", "create_vm"):
        body = ast.unparse(fns[name])
        assert "_gcp_account.blocked()" in body, name


def test_the_vm_manager_is_one_module_under_both_import_names():
    src = (REPO / "backend/core/gcp_vm_manager.py").read_text()
    tree = ast.parse(src)
    calls = [n for n in tree.body if isinstance(n, ast.Expr) and isinstance(n.value, ast.Call)
             and "_unify_module_identity" in ast.unparse(n.value.func)]
    assert calls, "gcp_vm_manager must unify its module identity at import"
    first_def = min(n.lineno for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)))
    assert calls[0].lineno < first_def          # before any singleton can exist twice


def test_the_account_state_is_one_module_under_both_import_names(account):
    assert importlib.import_module("core.gcp_account_state") is account


# -- ECAPA: a gate on loading does not apply to what is loaded ----------------

def _registry_method(name):
    from backend.voice_unlock.ml_engine_registry import MLEngineRegistry

    return getattr(MLEngineRegistry, name)


def test_the_local_engine_is_known_to_be_loaded_or_not():
    loaded = _registry_method("_local_ecapa_loaded")
    assert loaded(SimpleNamespace(_engines={"ecapa_tdnn": SimpleNamespace(is_loaded=True)})) is True
    assert loaded(SimpleNamespace(_engines={"ecapa_tdnn": SimpleNamespace(is_loaded=False)})) is False
    assert loaded(SimpleNamespace(_engines={})) is False
    assert loaded(SimpleNamespace()) is False            # never raises


def test_the_recovery_and_the_fallback_both_ask_before_gating_on_memory():
    fns = _functions(REPO / "backend/voice_unlock/ml_engine_registry.py")
    using = [name for name, fn in fns.items() if "_local_ecapa_loaded()" in ast.unparse(fn)]
    assert "_fallback_to_local_ecapa" in using and len(using) >= 2, using


# -- the start-up voice --------------------------------------------------------

def _say_pcm_output():
    src = (REPO / "backend/core/supervisor/unified_voice_orchestrator.py").read_text()
    fn = _functions(REPO / "backend/core/supervisor/unified_voice_orchestrator.py")["say_pcm_output"]
    ns: dict = {}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "say_pcm_output", "exec"), ns)  # noqa: S102
    return ns["say_pcm_output"], src


def test_the_container_say_writes_can_hold_the_samples_it_is_asked_for():
    fn, src = _say_pcm_output()
    suffix, fmt = fn(48000)
    assert fmt == "LEI16@48000"
    # little-endian PCM is WAV's; AIFF holds big-endian samples only
    assert (suffix, fmt[:2]) in ((".wav", "LE"), (".aiff", "BE"))
    assert 'f"LEI16@' not in src.replace('f"LEI16@{int(sample_rate)}"', "")   # no call site names its own format


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("say"), reason="needs macOS say")
def test_say_accepts_that_pairing(tmp_path):
    fn, _ = _say_pcm_output()
    suffix, fmt = fn(48000)
    out = tmp_path / f"voice{suffix}"
    done = subprocess.run(["say", "-o", str(out), "--data-format", fmt, "ready"], capture_output=True, text=True,
                          timeout=60)
    assert done.returncode == 0, done.stderr
    assert out.stat().st_size > 1000
    # ...and the pairing it replaced is the one that failed
    bad = subprocess.run(["say", "-o", str(tmp_path / "voice.aiff"), "--data-format", fmt, "ready"],
                         capture_output=True, text=True, timeout=60)
    assert bad.returncode != 0


# -- displays without a removed dependency -------------------------------------

def test_the_awareness_engine_no_longer_imports_the_removed_dependency():
    tree = ast.parse((REPO / "backend/vision/situational_awareness/core_engine.py").read_text())
    imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    imported |= {(n.module or "").split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert "pyautogui" not in imported


def test_displays_are_described_main_first_or_not_at_all():
    from backend.core import native_display

    found = native_display.displays()
    size = native_display.main_display_size()
    if not found:                                  # no display server: nothing is made up
        assert size is None
        return
    assert found[0]["is_primary"] and sum(d["is_primary"] for d in found) == 1
    assert size == (found[0]["width"], found[0]["height"]) and min(size) > 0


def test_no_display_server_is_an_empty_answer(monkeypatch):
    from backend.core import native_display

    monkeypatch.setitem(sys.modules, "Quartz", None)   # `import Quartz` raises ImportError
    assert native_display.displays() == [] and native_display.main_display_size() is None


# -- embeddings ----------------------------------------------------------------

def test_the_learning_database_builds_no_embedding_model_of_its_own():
    tree = ast.parse((REPO / "backend/intelligence/learning_database.py").read_text())
    built = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Call)
             and ast.unparse(n.func).endswith("SentenceTransformer")]
    assert built == []


def test_the_stored_voiceprint_is_read_off_the_event_loop():
    fn = _functions(REPO / "backend/voice_unlock/adaptive_enrollment.py")["import_stored_print"]
    assert isinstance(fn, ast.AsyncFunctionDef) and "run_in_executor" in ast.unparse(fn)


# -- the frontend auto-launch declaration -----------------------------------------

def _kernel_method(name):
    tree = ast.parse((REPO / "unified_supervisor.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "JarvisSystemKernel":
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name == name:
                    return item
    raise AssertionError(name)


def test_the_frontend_phase_asks_the_declaration_before_waiting_or_warning():
    phase = _kernel_method("_phase_frontend_transition")
    src = ast.unparse(phase)
    assert "frontend_autolaunch_enabled" in src
    # the failure warning is said only when the frontend was expected
    for node in ast.walk(phase):
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("logger.warning") \
                and "Frontend did not start" in ast.unparse(node):
            guards = [p for p in ast.walk(phase) if isinstance(p, ast.If) and node in ast.walk(p)
                      and "_frontend_declared_off" in ast.unparse(p.test)]
            assert guards, "the warning must be guarded by the declaration"
            break
    else:
        raise AssertionError("warning not found")


def test_with_auto_launch_off_no_start_task_is_made(monkeypatch):
    from backend.core import env_bootstrap

    monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "false")
    assert env_bootstrap.frontend_autolaunch_enabled() is False
    monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "true")
    assert env_bootstrap.frontend_autolaunch_enabled() is True
