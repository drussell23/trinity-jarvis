"""Scripts name the developer workspace through state_dirs (Phase 0.1d, PR 2b).

A script that works on the real checkout asks ``workspace_dir(root)``. One that
builds a throwaway checkout (a temp folder, a run copy, a bench worktree) names
the folder inside it by ``WORKSPACE_NAME`` only: ``workspace_dir`` would follow
an absolute ``JARVIS_OV_STATE_DIR`` and write fixtures into the real workspace.
"""
from __future__ import annotations

import ast
import importlib.util
import sys
from pathlib import Path

from backend.core import state_dirs

REPO_ROOT = Path(__file__).resolve().parents[2]

#: Scripts that build a throwaway checkout and then write inside it.
THROWAWAY = (
    "scripts/livefire_direction_inferrer_slice2.py", "scripts/livefire_direction_inferrer_slice3.py",
    "scripts/livefire_direction_inferrer_slice4.py", "scripts/livefire_sensor_governor_slice1.py",
    "scripts/livefire_inline_permission.py", "scripts/livefire_p1_5_hypothesis_ledger.py",
    "scripts/livefire_p1_curiosity_engine_v2.py",
)


def _load(rel: str):
    spec = importlib.util.spec_from_file_location(Path(rel).stem + "_under_test", REPO_ROOT / rel)
    assert spec is not None and spec.loader is not None, rel
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_throwaway_checkouts_never_follow_a_declared_workspace() -> None:
    for rel in THROWAWAY:
        tree = ast.parse((REPO_ROOT / rel).read_text())
        called = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        assert "_workspace_dir" not in called, f"{rel} writes into a temp checkout: use _WORKSPACE_NAME"


def test_the_remote_ledger_list_is_unchanged(monkeypatch) -> None:
    """The node resolves these in its own checkout, so the default must be the
    same relative list it was, whatever this machine's workspace is."""
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "/somewhere/else")
    monkeypatch.delenv("JARVIS_SENTINEL_AUTOPSY_LEDGERS", raising=False)
    mod = _load("scripts/sovereign_sentinel.py")

    class _Args:
        def __getattr__(self, _name):
            return None

    want = (".jarvis/goal_decomposition_ledger.jsonl", ".jarvis/intake_dlq.jsonl",
            ".jarvis/posture_current.jsonl", ".jarvis/posture_history.jsonl",
            ".jarvis/a1_trace.jsonl", ".jarvis/semantic_index.npz",
            ".ouroboros/sessions/*/summary.json", ".ouroboros/sessions/*/debug.log")
    assert mod.SentinelConfig.build(_Args()).autopsy_ledgers == want


def test_a_bench_child_is_told_its_seeded_workspace() -> None:
    src = (REPO_ROOT / "scripts/soak/slot_bench.py").read_text()
    launch = src.split("def launch_soak(", 1)[1].split("\ndef ", 1)[0]
    assert "_WORKSPACE_ENV: str(wt / _WORKSPACE_NAME)" in launch


def test_cwd_relative_defaults_keep_their_meaning(monkeypatch) -> None:
    monkeypatch.delenv(state_dirs.WORKSPACE_ENV, raising=False)
    assert _load("scripts/chaos_injector_ast.py").MANIFEST_REL_PATH == ".jarvis/chaos_manifest.json"
    monkeypatch.setenv(state_dirs.WORKSPACE_ENV, "/ws")
    assert _load("scripts/chaos_injector_ast.py").MANIFEST_REL_PATH == "/ws/chaos_manifest.json"
