"""The fan-out gate's memory dimension reads the machine's one memory verdict
(sovereign_state) whenever a fresh one exists, and its own probe only while
none does -- saying which decided."""
from __future__ import annotations

import os

import pytest

from backend.core import sovereign_state as ss
from backend.core.ouroboros.governance import memory_pressure_gate as mpg
from backend.core.ouroboros.governance.memory_pressure_gate import MemoryPressureGate, MemoryProbe, PressureLevel

ROOMY = MemoryProbe(free_pct=90.0, total_bytes=16 << 30, available_bytes=14 << 30, source="test")
TIGHT = MemoryProbe(free_pct=2.0, total_bytes=16 << 30, available_bytes=1 << 28, source="test")


def _gate(probe, verdict):
    return MemoryPressureGate(probe_fn=lambda: probe, verdict_fn=lambda: verdict)


def test_a_fresh_verdict_decides_even_against_the_gates_own_probe() -> None:
    detail = _gate(ROOMY, (PressureLevel.HIGH, "memory verdict HIGH")).pressure_detail()
    assert (detail.free_level, detail.memory_source) == (PressureLevel.HIGH, "memory verdict HIGH")
    calm = _gate(TIGHT, (PressureLevel.OK, "memory verdict GREEN")).pressure_detail()
    assert calm.free_level is PressureLevel.OK                          # psutil's "2% free" is not the truth


def test_without_a_fresh_verdict_the_own_probe_decides_and_says_why() -> None:
    detail = _gate(TIGHT, (None, "no fresh memory verdict: lease expired")).pressure_detail()
    assert detail.free_level is PressureLevel.CRITICAL
    assert detail.memory_source == "own probe (no fresh memory verdict: lease expired)"
    assert _gate(ROOMY, (None, "x")).snapshot()["memory_source"] == "own probe (x)"


@pytest.mark.parametrize("tier, level", [("GREEN", PressureLevel.OK), ("ELEVATED", PressureLevel.WARN),
                                         ("HIGH", PressureLevel.HIGH), ("CRITICAL", PressureLevel.CRITICAL)])
def test_each_tier_sets_the_level_the_policy_names(tier, level, monkeypatch) -> None:
    monkeypatch.setattr(ss, "fresh_tier", lambda: (tier, f"memory verdict {tier}"))
    assert mpg.read_memory_verdict() == (level, f"memory verdict {tier}")


def test_the_real_reader_takes_a_fresh_verdict_and_refuses_a_stale_one(tmp_path, monkeypatch) -> None:
    s = ss.settings()
    path, boot = tmp_path / s.file_name, "boot-test"
    from backend.core import state_dirs
    monkeypatch.setattr(ss, "_here", {"layout": state_dirs.get(), "s": s, "path": path, "boot": boot})
    assert mpg.read_memory_verdict()[0] is None                         # no file: no verdict
    state = ss.SovereignState(schema_version=1, clock=ss.clock(), generation_seq=1, writer_pid=os.getpid(),
                              writer_boot_session_uuid=boot, published_mono_ns=ss.now_ns(),
                              lease_ttl_ns=int(s.lease_ttl_s * 1e9), pressure_tier="HIGH",
                              pressure_velocity_mb_s=0.0, wired_gpu_mb=None, swap_used_mb=0.0,
                              available_headroom_mb=1000.0, reclaim_directives=[])
    ss.publish(state, str(path))
    assert mpg.read_memory_verdict() == (PressureLevel.HIGH, "memory verdict HIGH")
    monkeypatch.setitem(ss._here, "boot", "another-boot")
    level, why = mpg.read_memory_verdict()
    reason = ss.read(path, boot="another-boot", s=s).why
    assert level is None and reason and why == f"no fresh memory verdict: {reason}"


def test_the_verdict_is_looked_for_where_this_layout_keeps_it(tmp_path, monkeypatch) -> None:
    """A new folder layout (another test, another JARVIS_RUNTIME_DIR) is learned again, never
    read from the last one's folder."""
    from backend.core import state_dirs
    monkeypatch.setattr(ss, "_here", {"layout": object(), "s": None, "path": tmp_path / "old", "boot": "x"})
    ss.fresh_tier()
    assert ss._here["layout"] is state_dirs.get() and ss._here["path"] == ss.path(ss.settings())
