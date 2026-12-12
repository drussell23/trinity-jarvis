"""THE memory authority, running (live 2026-11-27: the second listen was
refused on 21 of 21 turns of a 16 GB Mac by the boot's "memory is abundant"
check -- while the broker every loader is meant to ask had never been started).

* The broker is started over the quantizer at boot, fenced by the boot's
  epoch, and serves a running assistant once the boot is done.
* What it measures is what the system can hand out WITHOUT PAGING: the
  reclaimable memory (free + inactive), less only what is promised to loads
  still under way -- not "total - wired - compressed", which counted every
  app's active memory as headroom.
* It refuses work while the machine pages or memory is critical (the page-in
  rate, not swap merely in use; never the kernel's warn), but never what the
  boot cannot do without.
* Its concurrency limit counts loads in flight, not models resident.
* The second listen loads its model only under a grant for what the model's
  files cost, commits it once resident, and is not used while memory strains.
"""
from __future__ import annotations

import asyncio
import dataclasses
import types
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import memory_quantizer as mq
from backend.core.memory_types import (BudgetPriority, KernelPressure, LeaseState, StartupPhase, ThrashState)
from backend.voice import second_hearing as sh

GB = 1024 ** 3


def vm(**kw):
    """A 16 GB Mac at work: little free, much inactive (what macOS hands out at once)."""
    base = dict(total=16 * GB, wired=3 * GB, active=7 * GB, inactive=5 * GB, compressed=2 * GB, free=1 * GB,
                available=6 * GB, percent=62.5)
    base.update(kw)
    return types.SimpleNamespace(**base)


@pytest.fixture
def quantizer(monkeypatch):
    q = mq.MemoryQuantizer()
    monkeypatch.setattr(mq.psutil, "virtual_memory", lambda: vm())
    monkeypatch.setattr(mq.psutil, "swap_memory",
                        lambda: types.SimpleNamespace(total=8 * GB, used=5 * GB, sin=0, sout=0, percent=60.0))

    async def normal():
        return mq.MemoryPressure.NORMAL

    async def no_pageins():
        return 0.0
    monkeypatch.setattr(q, "_get_memory_pressure_async", normal)
    monkeypatch.setattr(q, "_get_pagein_rate_async", no_pageins)
    return q


@pytest.fixture
def broker(quantizer, tmp_path, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    b = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "leases.json")
    monkeypatch.setattr(mbb, "_broker_instance", b)
    b.set_phase(StartupPhase.RUNTIME_INTERACTIVE)
    return b


def run(coro):
    return asyncio.run(coro)


# -- what is measured -------------------------------------------------------------------------------------

def test_headroom_is_what_can_be_handed_out_without_paging(quantizer):
    snap = run(quantizer.snapshot())
    assert snap.usable_bytes == 6 * GB                       # free + inactive, not 16 - 3 wired - 2 compressed
    assert snap.available_budget_bytes == 6 * GB


def test_only_loads_still_under_way_are_taken_off_what_is_reclaimable(quantizer, broker):
    grant = run(broker.request("a@v1", 1 * GB, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
    snap = run(quantizer.snapshot())
    assert broker.get_pending_bytes() == 1 * GB and snap.available_budget_bytes == 5 * GB
    run(grant.commit(1 * GB))                                # loaded: its pages are in "used" already
    snap = run(quantizer.snapshot())
    assert broker.get_pending_bytes() == 0 and snap.available_budget_bytes == 6 * GB
    assert snap.committed_bytes == 1 * GB                    # the cap still counts it


def test_a_platform_without_available_falls_back_to_free_and_inactive(quantizer, monkeypatch):
    shape = vm()
    del shape.available
    monkeypatch.setattr(mq.psutil, "virtual_memory", lambda: shape)
    assert run(quantizer.snapshot()).usable_bytes == 6 * GB


# -- strain -------------------------------------------------------------------------------------------------

def snap_with(quantizer, **changes):
    return dataclasses.replace(run(quantizer.snapshot()), **changes)


@pytest.mark.parametrize("changes,priority,strained", [
    ({}, BudgetPriority.RUNTIME_INTERACTIVE, False),
    ({"kernel_pressure": KernelPressure.WARN}, BudgetPriority.RUNTIME_INTERACTIVE, False),      # warn is not read
    ({"kernel_pressure": KernelPressure.CRITICAL}, BudgetPriority.RUNTIME_INTERACTIVE, True),
    ({"thrash_state": ThrashState.THRASHING}, BudgetPriority.BACKGROUND, True),
    ({"thrash_state": ThrashState.EMERGENCY}, BudgetPriority.BOOT_OPTIONAL, True),
    ({"thrash_state": ThrashState.EMERGENCY}, BudgetPriority.BOOT_CRITICAL, False),             # the boot's own
    ({"kernel_pressure": KernelPressure.CRITICAL}, BudgetPriority.BOOT_CRITICAL, False),
])
def test_memory_strains_on_paging_or_critical_pressure_never_on_warn(quantizer, changes, priority, strained):
    why = mbb.MemoryBudgetBroker.strained_by(snap_with(quantizer, pageins_per_sec=420.0, **changes), priority)
    assert bool(why) is strained
    if changes.get("thrash_state") and strained:
        assert "paging" in why and "420 page-ins/s" in why


def test_a_loaded_model_is_not_used_while_the_machine_pages(quantizer, broker, monkeypatch):
    assert run(broker.strained(BudgetPriority.RUNTIME_INTERACTIVE)) == ""
    monkeypatch.setattr(quantizer, "_thrash_state", "thrashing")
    assert "paging" in run(broker.strained(BudgetPriority.RUNTIME_INTERACTIVE))
    assert broker.latest_snapshot is not None and broker.latest_snapshot.thrash_state == ThrashState.THRASHING


def test_nothing_is_granted_while_the_machine_pages(quantizer, broker, monkeypatch):
    monkeypatch.setattr(quantizer, "_thrash_state", "thrashing")
    with pytest.raises(mbb.BudgetDeniedError, match="paging"):
        run(broker.request("a@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
    assert run(broker.request("boot@v1", 1, BudgetPriority.BOOT_CRITICAL, broker.current_phase)) is not None


def test_more_than_can_be_handed_out_is_refused(broker):
    with pytest.raises(mbb.BudgetDeniedError):
        run(broker.request("big@v1", 7 * GB, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))


# -- concurrency counts loads, not residents ------------------------------------------------------------

def test_models_resident_do_not_use_up_the_loads_allowed_at_once(broker):
    for name in ("a", "b", "c"):
        grant = run(broker.request(f"{name}@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
        run(grant.commit(1))
    assert run(broker.request("d@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase)) is not None


def test_loads_under_way_are_still_bounded(broker):
    for name in ("a", "b", "c"):
        run(broker.request(f"{name}@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
    with pytest.raises(mbb.BudgetDeniedError, match="loads under way"):
        run(broker.request("d@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))


# -- started at boot ----------------------------------------------------------------------------------------

def test_the_authority_starts_once_over_the_quantizer_in_the_boots_phase(quantizer, tmp_path, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    from backend.core import boot_epoch
    monkeypatch.setattr(boot_epoch, "get_epoch", lambda: 7)
    started = run(mbb.start_memory_authority(quantizer))
    assert started is mbb.get_memory_budget_broker() and started.current_epoch == 7
    assert started.current_phase == StartupPhase.BOOT_OPTIONAL and quantizer._broker_ref is started
    assert run(mbb.start_memory_authority(quantizer)) is started                     # once
    assert mbb.memory_authority_at_runtime() and started.current_phase == StartupPhase.RUNTIME_INTERACTIVE
    started.set_phase(StartupPhase.BACKGROUND)
    assert mbb.memory_authority_at_runtime() and started.current_phase == StartupPhase.BACKGROUND   # never back


def test_no_quantizer_or_a_fault_starts_nothing_and_the_boot_goes_on(quantizer, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    assert run(mbb.start_memory_authority(None)) is None and mbb.get_memory_budget_broker() is None

    async def broken(*a, **k):
        raise RuntimeError("no state dir")
    monkeypatch.setattr(mbb, "init_memory_budget_broker", broken)
    assert run(mbb.start_memory_authority(quantizer)) is None
    assert mbb.memory_authority_at_runtime() is False


def test_a_phase_that_cannot_move_is_reported_not_raised(broker, monkeypatch):
    broker.set_phase(StartupPhase.BOOT_OPTIONAL)
    monkeypatch.setattr(broker, "set_phase", lambda p: 1 / 0)
    assert mbb.memory_authority_at_runtime() is False


def test_the_boot_starts_it_after_the_quantizer_and_moves_it_once_startup_completes():
    source = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text(encoding="utf-8")
    monitoring = source.index('self.logger.info("[v266.0] MemoryQuantizer monitoring started (Phase 1)")')
    started = source.index("await start_memory_authority(_mq)")
    assert monitoring < started < monitoring + 600
    completed = source.index('log_startup_checkpoint("startup_complete")')
    lines = source[completed:completed + 900].splitlines()
    assert any(line.strip() == "memory_authority_at_runtime()" for line in lines)   # a call, not a comment


# -- the second listen, admitted --------------------------------------------------------------------------

POLICY = {"enabled": True, "low_tail_quantile": 0.2, "min_records": 5, "cold_min_word_confidence": 0.4,
          "min_snr_db": 10, "timeout_s": 2, "model": "base", "compute_type": "int8", "beam_size": 1,
          "no_speech_prob_max": 0.6, "compression_ratio_max": 2.4, "language": "en", "working_set_multiple": 2}


@pytest.fixture
def hearing(monkeypatch):
    sh.reset_for_tests()
    loads: List[Any] = []

    def load(found):
        loads.append(found["model"])
        sh._MODEL[sh._key(found)] = object()
        return sh._MODEL[sh._key(found)]
    monkeypatch.setattr(sh, "_model", load)
    monkeypatch.setattr(sh, "footprint_bytes", lambda found: 300 * 1024 * 1024)
    yield loads
    sh.reset_for_tests()


def test_a_16gb_mac_at_work_admits_the_second_listen_and_keeps_its_grant(broker, hearing):
    run(sh.admit(dict(POLICY)))
    (lease,) = broker.get_active_leases()
    assert hearing == ["base"] and lease.state == LeaseState.ACTIVE and lease.component_id == "second_hearing:base@v1"
    assert lease.actual_bytes == 300 * 1024 * 1024
    run(sh.admit(dict(POLICY)))                                                 # resident: no second load or grant
    assert hearing == ["base"] and len(broker.get_active_leases()) == 1


def test_without_the_authority_the_second_listen_does_not_run(monkeypatch, hearing):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    with pytest.raises(sh.NotAdmitted, match="no memory authority"):
        run(sh.admit(dict(POLICY)))
    assert hearing == []


def test_while_memory_strains_even_a_resident_model_is_not_used(broker, hearing, quantizer, monkeypatch):
    run(sh.admit(dict(POLICY)))
    monkeypatch.setattr(quantizer, "_thrash_state", "emergency")
    with pytest.raises(sh.NotAdmitted, match="paging"):
        run(sh.admit(dict(POLICY)))


def test_a_model_that_costs_more_than_is_reclaimable_is_not_loaded(broker, hearing, monkeypatch):
    monkeypatch.setattr(sh, "footprint_bytes", lambda found: 7 * GB)
    with pytest.raises(sh.NotAdmitted, match="memory:"):
        run(sh.admit(dict(POLICY)))
    assert hearing == [] and broker.get_active_leases() == []


def test_a_model_not_in_the_cache_is_not_admitted(broker, hearing, monkeypatch):
    def missing(found):
        raise FileNotFoundError("not cached")
    monkeypatch.setattr(sh, "footprint_bytes", missing)
    with pytest.raises(sh.NotAdmitted, match="not cached"):
        run(sh.admit(dict(POLICY)))


def test_a_load_that_fails_gives_its_grant_back(broker, monkeypatch):
    sh.reset_for_tests()
    monkeypatch.setattr(sh, "footprint_bytes", lambda found: 1024)
    monkeypatch.setattr(sh, "_model", lambda found: (_ for _ in ()).throw(RuntimeError("corrupt weights")))
    with pytest.raises(sh.NotAdmitted, match="did not load"):
        run(sh.admit(dict(POLICY)))
    assert broker.get_active_leases() == [] and broker.get_pending_bytes() == 0 and sh._LOADING == {}


def test_two_unsure_turns_share_one_load_and_a_turn_stopped_mid_load_does_not_leak_its_grant(broker, monkeypatch):
    sh.reset_for_tests()
    monkeypatch.setattr(sh, "footprint_bytes", lambda found: 1024)
    import threading
    gate = threading.Event()
    loads: List[str] = []

    def slow(found):
        loads.append("x")
        gate.wait(5)
        sh._MODEL[sh._key(found)] = object()
    monkeypatch.setattr(sh, "_model", slow)

    async def scenario():
        first = asyncio.ensure_future(sh.admit(dict(POLICY)))
        await asyncio.sleep(0.05)
        second = asyncio.ensure_future(sh.admit(dict(POLICY)))
        await asyncio.sleep(0.05)
        first.cancel()                                       # the first turn is stopped while the model loads
        gate.set()
        await second
        with pytest.raises(asyncio.CancelledError):
            await first
    run(scenario())
    assert loads == ["x"]
    (lease,) = broker.get_active_leases()
    assert lease.state == LeaseState.ACTIVE and broker.get_pending_bytes() == 0


def test_what_the_model_costs_is_measured_from_its_cached_files(tmp_path, monkeypatch):
    (tmp_path / "model.bin").write_bytes(b"x" * 1000)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "vocab.json").write_bytes(b"x" * 24)
    fake = types.ModuleType("faster_whisper.utils")
    seen: List[Any] = []
    fake.download_model = lambda name, local_files_only: seen.append((name, local_files_only)) or str(tmp_path)
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper.utils", fake)
    assert sh.footprint_bytes(dict(POLICY)) == 2048 and seen == [("base", True)]   # never a download
    empty = tmp_path / "empty"
    empty.mkdir()
    fake.download_model = lambda name, local_files_only: str(empty)
    with pytest.raises(FileNotFoundError):
        sh.footprint_bytes(dict(POLICY))


def test_the_turn_reports_why_it_was_not_heard_twice(monkeypatch):
    sh.reset_for_tests()
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: dict(POLICY) if name == "asr_second_hearing" else real(name, *a, **k))
    monkeypatch.setattr(mbb, "_broker_instance", None)
    from backend.voice import recognition as rec, recognition_ledger
    monkeypatch.setattr(recognition_ledger, "records", lambda now=None: [])
    words = tuple(rec.Word(t, c, c) for t, c in (("jarvis", 0.99), ("had", 0.28), ("it", 0.9)))
    from tests.voice.test_second_hearing import wav
    out = run(sh.hear(rec.Recognition(words, 0.7, 0.28), {"snr_db": 40.0}, wav()))
    assert out.escalated and out.reason == "not admitted: no memory authority is running"


@pytest.mark.parametrize("multiple", [0.5, 0, -1, "x"])
def test_a_cost_multiple_below_one_is_no_policy_at_all(monkeypatch, multiple):
    from backend.core import policy_file
    sh.reset_for_tests()
    monkeypatch.setattr(policy_file, "section", lambda name, *a, **k: dict(POLICY, working_set_multiple=multiple))
    assert sh.policy() is None
    monkeypatch.setattr(policy_file, "section", lambda name, *a, **k: dict(POLICY, working_set_multiple=1))
    assert sh.policy()["working_set_multiple"] == 1.0


def test_the_policy_declares_what_the_model_costs():
    from backend.core import policy_file
    sh.reset_for_tests()
    found = sh.policy()
    assert found is not None and found["working_set_multiple"] >= 1
    assert policy_file.section("asr_second_hearing")["working_set_multiple"] == found["working_set_multiple"]


# -- background work beside a running assistant (operator decision 2026-11-29) ---------------------------

def test_background_work_is_admitted_while_the_assistant_runs(broker):
    """O+V beside the kernel (ov_sibling): asked at BACKGROUND while the phase is RUNTIME_INTERACTIVE."""
    grant = run(broker.try_request("ov_sibling", 1 * GB, BudgetPriority.BACKGROUND, StartupPhase.BACKGROUND))
    assert grant is not None and grant.priority == BudgetPriority.BACKGROUND


def test_background_work_is_refused_past_what_can_be_handed_out(broker):
    assert run(broker.try_request("ov_sibling", 7 * GB, BudgetPriority.BACKGROUND, StartupPhase.BACKGROUND)) is None


def test_background_work_is_still_refused_while_the_boot_runs(broker):
    broker.set_phase(StartupPhase.BOOT_OPTIONAL)
    with pytest.raises(mbb.BudgetDeniedError, match="not allowed in phase BOOT_OPTIONAL"):
        run(broker.request("ov_sibling", 1, BudgetPriority.BACKGROUND, broker.current_phase))


def test_background_work_still_yields_to_a_growing_swap(quantizer, broker, monkeypatch):
    real = quantizer.snapshot

    async def swapping():
        from backend.core import memory_types
        return dataclasses.replace(await real(),
                                   swap_growth_rate_bps=memory_types._SWAP_HYSTERESIS_THRESHOLD_BPS + 1)
    monkeypatch.setattr(quantizer, "snapshot", swapping)
    with pytest.raises(mbb.BudgetDeniedError, match="Swap hysteresis"):
        run(broker.request("ov_sibling", 1, BudgetPriority.BACKGROUND, broker.current_phase))
    assert run(broker.request("turn@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase)) is not None


def test_background_work_shares_the_phases_load_limit(broker):
    for name in ("a", "b"):
        run(broker.request(f"{name}@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
    run(broker.request("ov_sibling", 1, BudgetPriority.BACKGROUND, broker.current_phase))
    with pytest.raises(mbb.BudgetDeniedError, match="loads under way"):
        run(broker.request("d@v1", 1, BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase))
