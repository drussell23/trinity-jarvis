"""The developer workspace has one resolver, and the user's own state is not in
the checkout (Phase 0.1d, PR 2a).

``state_dirs.workspace`` / ``workspace_dir`` are the developer workspace: O+V's
checkout-scoped state, developer profile only (desktop_distribution.md D2).
O+V's ``ov_state_dir`` delegates to them, so product code names that folder
without importing O+V, which consumer builds leave out. Audio captures, the
audio-plane lock, subprocess breakers and unlock metrics are the user's state;
they go to StateDirs roles.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from backend.core import state_dirs

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    for role, var in state_dirs.ROLE_ENV.items():
        monkeypatch.setenv(var, str(tmp_path / role))
    monkeypatch.delenv(state_dirs.WORKSPACE_ENV, raising=False)
    for var in ("JARVIS_CAPTURE_FORENSICS_DIR", "JARVIS_SUBPROC_BREAKER_LEDGER"):
        monkeypatch.delenv(var, raising=False)
    state_dirs.reset_for_tests()
    yield tmp_path
    state_dirs.reset_for_tests()


def test_the_workspace_defaults_to_dot_jarvis_beside_the_folder_asked_about(dirs, monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)
    assert state_dirs.workspace() == ".jarvis" == state_dirs.WORKSPACE_NAME
    assert state_dirs.workspace_dir() == tmp_path / ".jarvis"
    assert state_dirs.workspace_dir("/repo") == Path("/repo/.jarvis")


def test_a_declared_workspace_is_followed_relative_or_absolute(dirs, monkeypatch) -> None:
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "state/ws")
    assert state_dirs.workspace_dir("/repo") == Path("/repo/state/ws")
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "/elsewhere/ws")
    assert state_dirs.workspace_dir("/repo") == Path("/elsewhere/ws")


def test_a_checkouts_state_can_be_kept_elsewhere_for_readers_that_name_no_checkout(dirs, monkeypatch, tmp_path) -> None:
    """The one declaration a test session makes so that no reader of "the
    workspace" reaches the checkout the tests run from."""
    checkout, other, kept = tmp_path / "checkout", tmp_path / "other", tmp_path / "kept"
    checkout.mkdir()
    other.mkdir()
    monkeypatch.setenv(state_dirs.WORKSPACE_REDIRECT_ENV, f"  {checkout} {os.pathsep} {kept}  ")
    monkeypatch.chdir(checkout)
    assert state_dirs.workspace_root() == kept
    assert state_dirs.workspace_dir() == kept / ".jarvis"
    assert state_dirs.checkout_path(".jarvis/x.jsonl") == kept / ".jarvis" / "x.jsonl"
    assert state_dirs.checkout_path(Path(".ouroboros") / "y") == kept / ".ouroboros" / "y"
    assert state_dirs.workspace_dir("/repo") == Path("/repo/.jarvis")          # another checkout is not moved
    assert state_dirs.workspace_dir(other) == other / ".jarvis"
    monkeypatch.chdir(other)                                                   # ...and this one is, named from anywhere
    assert state_dirs.workspace_dir(checkout) == kept / ".jarvis"
    assert state_dirs.workspace_dir(str(checkout)) == kept / ".jarvis"
    assert state_dirs.workspace_here() == ".jarvis"                            # standing elsewhere: as it always was
    assert state_dirs.checkout_path(".jarvis/g.jsonl", root=checkout) == kept / ".jarvis" / "g.jsonl"
    assert state_dirs.checkout_path(".jarvis/g.jsonl", root="/repo") == Path("/repo/.jarvis/g.jsonl")
    assert state_dirs.checkout_path(".jarvis/g.jsonl") == other / ".jarvis" / "g.jsonl"
    monkeypatch.chdir(checkout)
    assert state_dirs.workspace_here() == str(kept / ".jarvis")
    assert state_dirs.checkout_path("/abs/x.jsonl") == Path("/abs/x.jsonl")
    assert state_dirs.checkout_path("~/x.jsonl") == Path.home() / "x.jsonl"
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "state/ws")
    assert state_dirs.workspace_dir() == kept / "state" / "ws"
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "/elsewhere/ws")
    assert state_dirs.workspace_dir() == Path("/elsewhere/ws")                 # an absolute workspace still wins
    monkeypatch.delenv(state_dirs.WORKSPACE_ENV)

    link = tmp_path / "link"                                                   # the same checkout by another name
    link.symlink_to(checkout, target_is_directory=True)
    monkeypatch.setenv(state_dirs.WORKSPACE_REDIRECT_ENV, f"{link}{os.pathsep}~/kept")
    assert state_dirs.workspace_root() == Path.home() / "kept"

    monkeypatch.chdir(Path.home())                                             # a checkout named from the home
    monkeypatch.setenv(state_dirs.WORKSPACE_REDIRECT_ENV, f"~{os.pathsep}{kept}")
    assert state_dirs.workspace_root() == kept

    monkeypatch.setenv(state_dirs.WORKSPACE_REDIRECT_ENV, f"{checkout}{os.pathsep}{kept}")
    monkeypatch.chdir(other)                                                   # any other folder is not moved
    assert state_dirs.workspace_root() == other
    assert state_dirs.workspace_dir() == other / ".jarvis"
    assert state_dirs.checkout_path(".jarvis/x.jsonl") == other / ".jarvis" / "x.jsonl"

    monkeypatch.chdir(checkout)
    for unusable in ("", "   ", str(kept), f"{checkout}{os.pathsep}", f"{os.pathsep}{kept}", f"{other}{os.pathsep}{kept}"):
        monkeypatch.setenv(state_dirs.WORKSPACE_REDIRECT_ENV, unusable)
        assert state_dirs.workspace_root() == checkout, unusable
    monkeypatch.delenv(state_dirs.WORKSPACE_REDIRECT_ENV)
    assert state_dirs.workspace_root() == checkout
    mapped = {state_dirs.WORKSPACE_REDIRECT_ENV: f"{checkout}{os.pathsep}/mapped"}
    assert state_dirs.workspace_root(mapped) == Path("/mapped")
    assert state_dirs.workspace_dir(env=mapped) == Path("/mapped/.jarvis")
    assert state_dirs.checkout_path("x", mapped) == Path("/mapped/x")
    assert state_dirs.workspace_root({}) == checkout


def test_ov_state_dir_is_the_same_rule(dirs, monkeypatch) -> None:
    from backend.core.ouroboros.governance import ov_state_dir as ov

    assert ov.ENV == state_dirs.WORKSPACE_ENV
    assert ov.ov_state_dir() == state_dirs.workspace_here() == str(state_dirs.workspace_dir())   # this session's redirect
    monkeypatch.delenv(state_dirs.WORKSPACE_REDIRECT_ENV, raising=False)
    assert ov.ov_state_dir() == state_dirs.workspace() == ".jarvis"
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "/ws")
    assert ov.ov_state_dir() == "/ws" == state_dirs.workspace()


def test_product_code_never_imports_o_plus_v_for_the_workspace() -> None:
    out = subprocess.run(["git", "grep", "-l", "ov_state_dir", "--", "*.py"], cwd=REPO_ROOT,
                         capture_output=True, text=True).stdout.split()
    outside = [p for p in out if not p.startswith(("backend/core/ouroboros/", "tests/"))]
    assert not outside, f"use backend.core.state_dirs.workspace_dir (O+V is not in consumer builds): {outside}"


def test_the_users_audio_goes_to_their_data_folder(dirs, monkeypatch, tmp_path) -> None:
    from backend.audio import capture_forensics

    monkeypatch.chdir(tmp_path)
    assert capture_forensics.incident_root() == dirs / "data" / "capture_forensics"
    src = (REPO_ROOT / "backend/voice/streaming_stt.py").read_text()
    assert '_sd.get().data_dir / "stt_rejected"' in src


def test_subprocess_breakers_are_runtime_state(dirs) -> None:
    from backend.core import bounded_subprocess

    assert bounded_subprocess.breaker_ledger_path() == dirs / "runtime" / "subprocess_breakers.json"


def test_the_checkout_mute_is_the_workspace_and_the_user_mute_is_data(dirs, monkeypatch, tmp_path) -> None:
    from backend.core import voice_mute

    monkeypatch.chdir(tmp_path)
    here, home = voice_mute.sentinel_paths()
    assert Path(here) == tmp_path / ".jarvis" / voice_mute.SENTINEL_NAME
    assert Path(home) == dirs / "data" / voice_mute.SENTINEL_NAME


def test_unlock_metrics_default_to_the_data_folder(dirs) -> None:
    from backend.voice_unlock.unlock_metrics_logger import UnlockMetricsLogger

    assert UnlockMetricsLogger().log_dir == dirs / "data" / "logs" / "unlock_metrics"


def test_the_audio_plane_lock_is_in_the_one_lock_folder() -> None:
    src = (REPO_ROOT / "backend/audio/audio_plane_host.py").read_text()
    assert '_sd.get().locks_dir / "audio_plane.lock"' in src
    assert 'root / ".jarvis"' not in src
