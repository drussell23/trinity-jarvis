"""K1: one boot memory rule, asked by every loader (memory-sovereign design §12).

Prewarm imported torch, transformers and sklearn with no memory check while
the kernel's phase-2 gate skipped the same libraries below a 20 GB literal.
Now both ask ``memory_budget_broker.may_load``: a module's cost (measured in
the policy, then learned from each load, ``load_costs``) must fit the memory
authority's admission on a reading taken when the loader reaches it.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import sys
import time
import types

import pytest

from backend.core import load_costs, memory_budget_broker as mbb, prewarm
from backend.core import memory_quantizer as mq
from backend.core.memory_types import KernelPressure
from tests.core.test_memory_authority import GB, broker, quantizer, vm  # noqa: F401 -- fixtures

MB = 1024 * 1024
POLICY = {"loads": {"priority": "BOOT_OPTIONAL", "margin": 0.25, "authority_wait_s": 5,
                    "unknown_cost_mb": 256, "learn_weight": 0.25, "min_learned_mb": 0,
                    "measured_mb": {"torch": 156}}}
S = load_costs.parse(POLICY)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def kept(tmp_path, monkeypatch):
    path = tmp_path / "memory" / "load_costs.json"
    monkeypatch.setattr(load_costs, "_path", lambda: path)
    monkeypatch.setattr(load_costs, "settings", lambda: S)
    return path


# -- the policy ---------------------------------------------------------------------------------------------

def test_the_policy_parses():
    assert S == load_costs.Loads("BOOT_OPTIONAL", 0.25, 5.0, 256.0, 0.25, 0.0, {"torch": 156.0})


@pytest.mark.parametrize("change", [
    {"priority": "SOMETIMES"}, {"margin": -0.1}, {"authority_wait_s": -1}, {"unknown_cost_mb": 0},
    {"learn_weight": 0}, {"learn_weight": 1.5}, {"margin": True}, {"measured_mb": {"torch": -1}},
    {"measured_mb": {"torch": "lots"}}, {"measured_mb": [156]}, {"margin": None},
    {"min_learned_mb": -0.1}, {"min_learned_mb": None}, {"min_learned_mb": True},
])
def test_a_malformed_policy_is_no_policy(change):
    assert load_costs.parse({"loads": {**POLICY["loads"], **change}}) is None


def test_a_missing_section_is_no_policy():
    assert load_costs.parse({}) is None and load_costs.parse({"loads": "x"}) is None


def test_the_edges_of_the_ranges_are_valid():
    edge = {**POLICY["loads"], "margin": 0, "authority_wait_s": 0, "learn_weight": 1, "min_learned_mb": 0,
            "measured_mb": {"x": 0}}
    assert load_costs.parse({"loads": edge}) is not None


# -- costs: measured, then learned ------------------------------------------------------------------------

def test_a_cost_is_learned_then_measured_then_the_unknown_price():
    assert load_costs.cost_bytes("torch", S) == 156 * MB
    assert load_costs.cost_bytes("never.seen", S) == 256 * MB
    load_costs.record("torch", 100 * MB, S)
    assert load_costs.cost_bytes("torch", S) == 100 * MB


def test_each_load_moves_the_cost_by_the_learn_weight(kept):
    assert load_costs.record("m", 100 * MB, S) == 100.0
    assert load_costs.record("m", 200 * MB, S) == 125.0
    assert load_costs.record("m", -5 * MB, S) is None              # memory freed meanwhile: refused
    assert load_costs.learned() == {"m": 125.0}
    assert oct(os.stat(kept).st_mode & 0o777) == "0o600"


def test_an_unreadable_file_teaches_nothing(kept):
    kept.parent.mkdir(parents=True)
    for text in ("{not json", "[1, 2]", '{"torch": "big", "ok": -3}'):
        kept.write_text(text)
        assert load_costs.learned() == {}


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    """A module of this test's own that nothing has loaded yet."""
    name = f"k1_fresh_{tmp_path.name.replace('-', '_')}"
    (tmp_path / f"{name}.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield name
    sys.modules.pop(name, None)


def test_a_load_is_measured_and_learned(monkeypatch, fresh):
    readings = iter([1000 * MB, 1040 * MB])
    monkeypatch.setattr(load_costs, "resident_bytes", lambda: next(readings))
    assert run(load_costs.load(fresh)) is sys.modules[fresh]
    assert load_costs.learned() == {fresh: 40.0}


@pytest.mark.parametrize("readings", [(None, None), (None, 5 * MB), (5 * MB, None)])
def test_an_unmeasurable_load_still_loads_and_is_not_a_fault(readings, monkeypatch, caplog, fresh):
    it = iter(readings)
    monkeypatch.setattr(load_costs, "resident_bytes", lambda: next(it))
    assert run(load_costs.load(fresh)) is sys.modules[fresh]
    assert load_costs.learned() == {} and "[LoadCosts]" not in caplog.text


def test_a_failed_import_is_raised_and_teaches_nothing():
    with pytest.raises(ImportError):
        run(load_costs.load("no_such_module_k1"))
    assert load_costs.learned() == {}


# -- the one answer -----------------------------------------------------------------------------------------

def test_a_module_that_fits_is_admitted(broker):
    assert run(mbb.may_load("torch")) == (True, "156 MB fits")


def test_a_module_that_does_not_fit_is_not_admitted_and_says_why(broker):
    load_costs.record("huge", 6 * 1024 * MB, S)                     # 6 GB (+25%) of 4.4 GB headroom
    allowed, why = run(mbb.may_load("huge"))
    assert not allowed and why.startswith("6144 MB (+25%) does not fit: ") and "MB of headroom" in why


def test_the_margin_is_part_of_the_answer(broker):
    load_costs.record("tight", 4 * 1024 * MB, S)                     # 4 GB fits 4.4 GB; 5 GB with +25% does not
    assert run(mbb.may_load("tight"))[0] is False


def test_a_running_authority_answers_without_waiting(broker):
    t0 = time.monotonic()
    run(mbb.may_load("torch"))
    assert time.monotonic() - t0 < 1


def test_an_authority_that_started_unannounced_is_found_at_the_end_of_the_wait(broker, monkeypatch):
    monkeypatch.setattr(load_costs, "settings", lambda: dataclasses.replace(S, authority_wait_s=0.1))
    running = mbb._broker_instance
    monkeypatch.setattr(mbb, "_broker_instance", None)

    async def go():
        asking = asyncio.ensure_future(mbb.may_load("torch"))
        await asyncio.sleep(0)
        mbb._broker_instance = running                               # set without start_memory_authority
        return await asking
    assert run(go()) == (True, "156 MB fits")


def test_a_machine_under_critical_pressure_admits_nothing(broker, quantizer, monkeypatch):
    real = quantizer.snapshot

    async def critical(*a, **k):
        return dataclasses.replace(await real(*a, **k), kernel_pressure=KernelPressure.CRITICAL)
    monkeypatch.setattr(quantizer, "snapshot", critical)
    assert run(mbb.may_load("torch")) == (False, "156 MB (+25%) does not fit: memory pressure is critical")


def test_a_bigger_mac_loads_more_by_the_same_rule(broker, monkeypatch):
    load_costs.record("huge", 6 * 1024 * MB, S)
    monkeypatch.setattr(mq.psutil, "virtual_memory", lambda: vm(total=64 * GB, available=40 * GB))
    assert run(mbb.may_load("huge"))[0] is True


def test_the_reading_is_taken_when_asked(broker, monkeypatch):
    load_costs.record("big", 2 * 1024 * MB, S)                      # 2.5 GB with margin, of 4.4 then 1.4 GB
    assert run(mbb.may_load("big"))[0] is True
    monkeypatch.setattr(mq.psutil, "virtual_memory", lambda: vm(available=3 * GB, inactive=2 * GB))
    assert run(mbb.may_load("big"))[0] is False


def test_no_policy_loads_nothing(broker, monkeypatch):
    monkeypatch.setattr(load_costs, "settings", lambda: None)
    assert run(mbb.may_load("torch")) == (False, "no valid memory_sovereign.loads policy")


def test_no_authority_loads_nothing(monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    monkeypatch.setattr(load_costs, "settings", lambda: dataclasses.replace(S, authority_wait_s=0.05))
    assert run(mbb.may_load("torch")) == (False, "no memory authority within 0.05s")


def test_a_loader_early_is_answered_the_moment_the_authority_starts(quantizer, tmp_path, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    real = mbb.init_memory_budget_broker
    monkeypatch.setattr(mbb, "init_memory_budget_broker",
                        lambda q, epoch: real(q, epoch, lease_file=tmp_path / "leases.json"))

    async def go():
        asking = asyncio.ensure_future(mbb.may_load("torch"))      # waits up to 5 s
        await asyncio.sleep(0)
        t0 = time.monotonic()
        await mbb.start_memory_authority(quantizer)
        return await asking, time.monotonic() - t0
    answer, waited = run(go())
    assert answer == (True, "156 MB fits") and waited < 1 and mbb._AUTHORITY_WAITERS == []


@pytest.mark.parametrize("fail", ["no_quantizer", "init_raises"])
def test_an_authority_that_will_not_start_releases_its_waiters_at_once(fail, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)

    async def boom(*a, **k):
        raise RuntimeError("no")
    monkeypatch.setattr(mbb, "init_memory_budget_broker", boom)

    async def go():
        asking = asyncio.ensure_future(mbb.may_load("torch"))
        await asyncio.sleep(0)
        t0 = time.monotonic()
        await mbb.start_memory_authority(None if fail == "no_quantizer" else object())
        return await asking, time.monotonic() - t0
    answer, waited = run(go())
    assert answer == (False, "no memory authority within 5s") and waited < 1


def test_the_answer_never_raises(broker, monkeypatch):
    async def broken():
        raise OSError("vm_stat")
    monkeypatch.setattr(broker, "reading", broken)
    assert run(mbb.may_load("torch")) == (False, "the memory authority could not answer: OSError: vm_stat")


# -- prewarm asks it, entry by entry ------------------------------------------------------------------------

@pytest.fixture
def modules(tmp_path, monkeypatch):
    for name in ("k1_small", "k1_large"):
        (tmp_path / f"{name}.py").write_text("LOADED = True\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(prewarm, "prewarm_modules", lambda: ("k1_small", "k1_large", "json"))
    yield
    for name in ("k1_small", "k1_large"):
        sys.modules.pop(name, None)


def test_prewarm_loads_only_what_the_authority_admits(modules, monkeypatch):
    asked = []

    async def may_load(name):
        asked.append(name)
        return (name == "k1_small", "fits" if name == "k1_small" else "1 MB does not fit: no")
    monkeypatch.setattr(mbb, "may_load", may_load)
    monkeypatch.setattr(prewarm, "_stats", {**prewarm._stats})
    readings = iter([100 * MB, 103 * MB])                             # what loading k1_small added: 3 MB
    monkeypatch.setattr(load_costs, "resident_bytes", lambda: next(readings))
    run(prewarm._run())
    stats = prewarm.prewarm_stats()
    assert asked == ["k1_small", "k1_large"]                         # json is loaded already: not asked
    assert "k1_small" in sys.modules and "k1_large" not in sys.modules
    assert stats["warmed"] == ["k1_small"] and stats["denied"] == ["k1_large: 1 MB does not fit: no"]
    assert load_costs.learned() == {"k1_small": 3.0} and stats["done"] is True


def test_prewarm_says_what_was_not_loaded(modules, monkeypatch, caplog):
    async def deny(name):
        return False, "no"
    monkeypatch.setattr(mbb, "may_load", deny)
    monkeypatch.setattr(prewarm, "_stats", {**prewarm._stats})
    caplog.set_level("INFO", logger=prewarm.logger.name)
    run(prewarm._run())
    assert "not loaded, by the memory authority: k1_small: no; k1_large: no" in caplog.text


# -- the kernel's phase-2 gate asks it too --------------------------------------------------------------

def test_the_kernel_applies_a_shim_only_to_an_admitted_library(monkeypatch):
    import logging
    import unified_supervisor as us
    loaded, shims = [], []

    async def may_load(name):
        return name == "torch", "why"

    async def load(name):
        loaded.append(name)
    monkeypatch.setattr(mbb, "may_load", may_load)
    monkeypatch.setattr(load_costs, "load", load)
    monkeypatch.setattr(us, "_apply_pytorch_compat", lambda: shims.append("torch"))
    monkeypatch.setattr(us, "_apply_transformers_security_bypass", lambda: shims.append("transformers"))
    run(us._apply_admitted_ml_shims(logging.getLogger("k1")))
    assert loaded == ["torch"] and shims == ["torch"]


def test_no_loader_keeps_a_ram_literal():
    import inspect
    import unified_supervisor as us
    assert "20 * 1024 ** 3" not in inspect.getsource(us.JarvisSystemKernel)
