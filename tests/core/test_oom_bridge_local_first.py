"""The OOM bridge routes to a cloud lane only where one can exist (2026-10-19).

On a host serving a 30B model, memory pressure sits above 75 % in normal
running. The bridge's cloud-trigger rule turned that into "offload to GCP" --
for a 50 MB screen analysis with 10 GB free -- and with no GCP lane the
analyzer skipped every analysis for the session. Cloud routing now applies
only when a cloud lane is possible; otherwise absolute local headroom decides.
"""
from __future__ import annotations

import types
from pathlib import Path

import pytest

from backend.core import gcp_oom_prevention_bridge as oom


def _bridge():
    bridge = object.__new__(oom.GCPOOMPreventionBridge) if hasattr(oom, "GCPOOMPreventionBridge") \
        else None
    if bridge is None:
        cls = next(v for v in vars(oom).values()
                   if isinstance(v, type) and hasattr(v, "_make_intelligent_decision"))
        bridge = object.__new__(cls)
    bridge._gcp_vm_manager = None
    return bridge


def _decide(bridge, *, available_gb, required_gb, pressure, cloud_possible):
    return bridge._make_intelligent_decision(
        component="vision_analysis", available_gb=available_gb, required_gb=required_gb,
        remaining_after_load=available_gb - required_gb, pressure=pressure,
        thresholds=oom.OOM_PREVENTION_THRESHOLDS, recommendations=[],
        cloud_possible=cloud_possible,
    )


def test_steady_state_pressure_without_a_cloud_runs_locally():
    """The 2026-10-19 case: 84 % pressure, 10 GB free, 50 MB needed, no GCP."""
    decision, local, gcp_required, *_ = _decide(
        _bridge(), available_gb=10.0, required_gb=0.05, pressure=84.2, cloud_possible=False)
    assert decision is oom.MemoryDecision.LOCAL and local and not gcp_required


def test_critical_pressure_without_a_cloud_is_judged_by_real_headroom():
    decision, local, *_ = _decide(
        _bridge(), available_gb=8.0, required_gb=0.05, pressure=92.0, cloud_possible=False)
    assert decision is oom.MemoryDecision.LOCAL and local


def test_a_load_that_would_leave_the_host_critical_is_refused_without_a_cloud():
    critical = oom.OOM_PREVENTION_THRESHOLDS["critical_ram_gb"]
    decision, local, gcp_required, reason, *_ = _decide(
        _bridge(), available_gb=critical + 0.5, required_gb=1.0, pressure=60.0, cloud_possible=False)
    assert decision is oom.MemoryDecision.ABORT and not local and not gcp_required
    assert "no cloud lane" in reason


def test_with_a_cloud_lane_the_cloud_rules_are_unchanged():
    decision, local, gcp_required, *_ = _decide(
        _bridge(), available_gb=10.0, required_gb=0.05, pressure=84.2, cloud_possible=True)
    assert decision is oom.MemoryDecision.CLOUD and not local and gcp_required


# ------------------------------------------------------- can a cloud exist?
def _no_gcp(monkeypatch, tmp_path):
    for name in ("GCP_PROJECT_ID", "GOOGLE_CLOUD_PROJECT", "GOOGLE_APPLICATION_CREDENTIALS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLOUDSDK_CONFIG", str(tmp_path / "gcloud"))


def test_no_manager_project_or_credentials_means_no_cloud(monkeypatch, tmp_path):
    _no_gcp(monkeypatch, tmp_path)
    assert _bridge()._cloud_lane_possible() is False


def test_an_enabled_manager_is_a_cloud(monkeypatch, tmp_path):
    _no_gcp(monkeypatch, tmp_path)
    bridge = _bridge()
    bridge._gcp_vm_manager = types.SimpleNamespace(enabled=True)
    assert bridge._cloud_lane_possible() is True


def test_a_project_with_credentials_can_be_auto_enabled(monkeypatch, tmp_path):
    _no_gcp(monkeypatch, tmp_path)
    (tmp_path / "gcloud").mkdir()
    (tmp_path / "gcloud" / "application_default_credentials.json").write_text("{}")
    monkeypatch.setenv("GCP_PROJECT_ID", "proj")
    monkeypatch.setitem(oom.OOM_PREVENTION_THRESHOLDS, "auto_enable_gcp_on_critical", True)
    assert _bridge()._cloud_lane_possible() is True
    monkeypatch.setitem(oom.OOM_PREVENTION_THRESHOLDS, "auto_enable_gcp_on_critical", False)
    assert _bridge()._cloud_lane_possible() is False


def test_windows_credentials_are_looked_for_where_gcloud_keeps_them(monkeypatch, tmp_path):
    for name in ("GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_CONFIG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(oom.sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    assert oom._gcp_credentials_present() is False
    (tmp_path / "gcloud").mkdir()
    (tmp_path / "gcloud" / "application_default_credentials.json").write_text("{}")
    assert oom._gcp_credentials_present() is True


def test_the_check_passes_whether_a_cloud_is_possible():
    src = Path("backend/core/gcp_oom_prevention_bridge.py").read_text(encoding="utf-8")
    assert "cloud_possible=self._cloud_lane_possible()," in src
