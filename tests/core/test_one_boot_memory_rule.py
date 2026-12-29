"""K1: one boot memory rule, asked by every loader (memory-sovereign design §12).

Prewarm imported torch, transformers and sklearn with no memory check while
the kernel's phase-2 gate skipped the same libraries below a 20 GB literal.
Now both ask ``memory_budget_broker.may_load``: a module's cost (measured in
the policy, then learned from each load, ``load_costs``) must fit the memory
authority's admission on a reading taken when the loader reaches it.

The literal itself is held out of every file of ``backend/`` and the kernel,
however it is written (``20 << 30``, ``20 * GB``, ``21474836480``): the check
used to read the kernel class's text for one spelling while four modules kept
the same switch at import (2026-12-28). All four were one switch -- "a small
machine prefers the GCP cloud" -- so whether there is a cloud to prefer is now
the one switch's (``cloud_switch.gcp_enabled``), and a quantity of memory compared with a
number written in the file (``total_gb < 20``) only ever goes down.
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import functools
import json
import logging
import os
import sys
import time
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import cloud_switch, load_costs, memory_budget_broker as mbb, prewarm
from backend.core import memory_quantizer as mq
from backend.core.memory_types import KernelPressure
from backend.core.ouroboros.governance import function_length
from tests import derived_cache
from tests.core import memory_literals
from tests.core.memory_literals import called as _called, folded as _folded, memory_bounds, ram_literals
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


# -- no file keeps the machine-size literal -----------------------------------------------------------
# What is read out of a file is tests/core/memory_literals.py's; which files, and when one is read
# again, is here.

REPO = Path(__file__).resolve().parents[2]
KERNEL = "unified_supervisor.py"
#: The one module whose own numbers are the rule.
RULE_MODULES = ("backend/core/memory_budget_broker.py",)
Stamps = Dict[str, List[int]]


def _guarded() -> List[str]:
    files = function_length.all_files(REPO)
    assert files is not None, "git lists the files this guard reads"
    return [path for path in files if path == KERNEL or path.startswith("backend/")]


def _stamps(paths: List[str]) -> Stamps:
    """Each file's size and modification time; a file that is gone has none."""
    found = {}
    for path in paths:
        try:
            found[path] = derived_cache.stamp(REPO / path)
        except OSError:
            continue
    return found


def _read_all(paths: List[str], workers: int) -> List[Any]:
    """The findings of every path, in order: in *workers* processes, or here when one or few."""
    jobs = [(str(REPO), path) for path in paths]
    if workers <= 1 or len(jobs) <= workers:
        return [memory_literals.read_path(job) for job in jobs]
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(memory_literals.read_path, jobs, chunksize=max(1, len(jobs) // (workers * 8))))


def _current(kept: Dict[str, Any], stamps: Stamps, workers: int) -> Dict[str, List[Any]]:
    """path -> [stamp, findings]: the kept pair while the file is as it was, else read again."""
    same = {path for path, stamp in stamps.items()
            if isinstance(kept.get(path), list) and len(kept[path]) == 2 and kept[path][0] == stamp}
    changed = [path for path in stamps if path not in same]
    read = dict(zip(changed, _read_all(changed, workers)))
    seen = {path: kept[path] if path in same else [stamps[path], read[path]] for path in stamps}
    return {path: pair for path, pair in seen.items() if pair[1] is not None}


@functools.lru_cache(maxsize=None)
def _scanned() -> Dict[str, List[List[int]]]:
    """Each guarded file's findings. A file is parsed again only when its size or modification time
    is not the one its findings were kept under, or when the reader has changed: the answer is the
    one a full read gives (tests/derived_cache.py). A first read of everything runs in as many
    processes as the policy gives a full scan (engineering.function_length.full_scan_workers)."""
    name = f"memory_literals-{derived_cache.digest(str(REPO))}"
    key = ["memory_literals", 1, derived_cache.content(Path(memory_literals.__file__)), sys.version_info[:2]]
    kept = derived_cache.load(name, key)
    kept = kept if isinstance(kept, dict) else {}
    seen = _current(kept, _stamps(_guarded()), function_length.rule().full_scan_workers)
    if seen != kept:
        derived_cache.store(name, key, seen)
    return {path: pair[1] for path, pair in seen.items()}


def test_no_file_of_the_backend_or_the_kernel_keeps_the_machine_size_literal():
    scanned = _scanned()
    assert KERNEL in scanned and len(scanned) > 1000             # the whole of it, not a handful
    kept = {path: switch for path, (switch, _) in scanned.items() if switch}
    assert kept == {}, "ask memory_budget_broker.may_load: the size of the machine is the authority's to judge"


BOUNDS = Path(__file__).with_name("memory_bound_baseline.json")


def _written_bounds(scanned: Dict[str, List[List[int]]]) -> Dict[str, int]:
    """How many bounds each file writes. The rule module's own numbers are the rule: not counted."""
    return {path: len(bounds) for path, (_, bounds) in scanned.items() if bounds and path not in RULE_MODULES}


def test_the_rules_own_numbers_are_not_counted_and_a_file_without_a_bound_is_not_named():
    scanned = {RULE_MODULES[0]: [[], [4, 9]], "backend/a.py": [[], [3, 8]], "backend/b.py": [[7], []]}
    assert _written_bounds(scanned) == {"backend/a.py": 2}


def test_memory_bounds_written_in_a_file_only_go_down():
    baseline = json.loads(BOUNDS.read_text())
    found = _written_bounds(_scanned())
    grew = {path: (baseline.get(path, 0), n) for path, n in found.items() if n > baseline.get(path, 0)}
    assert grew == {}, f"a bound on memory belongs to the policy (memory_sovereign), not to a number here: {grew}"
    shrank = {path: (n, found.get(path, 0)) for path, n in baseline.items() if found.get(path, 0) < n}
    assert shrank == {}, f"fewer written bounds than the baseline: lower {BOUNDS.name} to match: {shrank}"


def test_the_bounds_baseline_names_only_files_that_exist_and_never_the_rule():
    baseline = json.loads(BOUNDS.read_text())
    assert all((REPO / path).is_file() and n > 0 for path, n in baseline.items())
    assert not set(baseline) & set(RULE_MODULES)


def test_a_file_is_read_again_only_when_it_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    (tmp_path / "a.py").write_text("x = total < 20 << 30\n")
    (tmp_path / "bad.py").write_text("def (:\n")
    first = _current({}, _stamps(["a.py", "bad.py", "gone.py"]), 1)
    assert first == {"a.py": [derived_cache.stamp(tmp_path / "a.py"), [[1], []]]}      # unreadable: not kept
    monkeypatch.setattr(memory_literals, "read_path", lambda job: pytest.fail(f"read again: {job}"))
    assert _current(first, _stamps(["a.py"]), 1) == first                             # as it was: not read again
    monkeypatch.undo()
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    (tmp_path / "a.py").write_text("x = total_gb < 16  # now a bound\n")
    now = _current(first, _stamps(["a.py"]), 1)
    assert now["a.py"][1] == [[], [1]] and now["a.py"][0] != first["a.py"][0]
    assert _current({"a.py": [now["a.py"][0]]}, _stamps(["a.py"]), 1) == now           # not a pair: read again


def test_a_first_read_of_many_files_runs_in_one_pool_and_gives_what_one_process_gives(tmp_path, monkeypatch):
    import concurrent.futures as futures
    monkeypatch.setattr(sys.modules[__name__], "REPO", tmp_path)
    names = [f"m{n}.py" for n in range(9)]
    for n, name in enumerate(names):
        (tmp_path / name).write_text("x = total < 20 << 30\n" if n % 2 else "x = total_gb < 16\n")
    made, real = [], futures.ProcessPoolExecutor
    monkeypatch.setattr(futures, "ProcessPoolExecutor", lambda **k: made.append(k) or real(**k))
    here, pooled = _read_all(names, 1), _read_all(names, 2)
    assert here == pooled == [[[1], []] if n % 2 else [[], [1]] for n in range(9)]
    assert made == [{"max_workers": 2}]                              # one worker: read here; two: one pool
    assert _read_all(names[:2], 2) == here[:2] and len(made) == 1    # no more files than workers: read here


def test_the_scan_is_kept_once_and_neither_read_nor_written_again_while_nothing_changed(tmp_path, monkeypatch):
    here = sys.modules[__name__]
    (tmp_path / "a.py").write_text("x = total_gb < 16\n")
    monkeypatch.setattr(here, "REPO", tmp_path)
    monkeypatch.setattr(here, "_guarded", lambda: ["a.py"])
    monkeypatch.setenv(derived_cache.ENV, str(tmp_path / "kept"))
    stored, store = [], derived_cache.store
    monkeypatch.setattr(derived_cache, "store", lambda *a: stored.append(a[0]) or store(*a))
    scan = _scanned.__wrapped__                                      # past this process's own memo
    assert scan() == {"a.py": [[], [1]]} and len(stored) == 1
    monkeypatch.setattr(memory_literals, "read_path", lambda job: pytest.fail(f"read again: {job}"))
    assert scan() == {"a.py": [[], [1]]} and len(stored) == 1


@pytest.mark.parametrize("source, lines", [
    ("if total_gb < 20:\n    pass\n", [1]),
    ("if 20.0 > total_gb:\n    pass\n", [1]),
    ("if self.total_ram_gb <= 16:\n    pass\n", [1]),
    ("if cfg._available_memory_gb >= 2.5:\n    pass\n", [1]),
    ("x = mem_gb < 8 or ram_gb < 8\n", [1, 1]),
    ("x = 4 < available_gb < 12\n", [1]),
    ("import psutil\nif psutil.virtual_memory().total / (1024 ** 3) < 20:\n    pass\n", [2]),
    ("import psutil\nx = psutil.virtual_memory().available < 2 * 1024 ** 3\n", [2]),
    ("x = round(total_gb, 1) < 20\n", [1]),
    ("SMALL_GB = 16\nx = total_gb <= SMALL_GB\n", [2]),                  # a constant of the file is still written there
    ("x = [g for g in sizes if g.memory_gb > 32]\n", [1]),
    ("x = SYSTEM_RAM_GB < 24\n", [1]),
])
def test_a_quantity_of_memory_against_a_written_number_is_a_bound(source, lines):
    assert memory_bounds(source) == lines


@pytest.mark.parametrize("source", [
    "x = timeout_s < 20\n",
    "x = retries > 3 and age_s < 60\n",
    "x = total_gb > 0\n",                                                # is there any: not a bound
    "x = available_gb <= 0.0\n",
    "x = total_gb < threshold_gb\n",                                     # two quantities: the bound is elsewhere
    "x = total_gb < float(os.getenv('MIN_GB', '8'))\n",
    "x = total_gb < settings.min_gb\n",
    "x = disk_total_gb < 20\n",                                          # a disk's
    "x = total_gbps < 20\n",
    "x = total < 20\n",
    "import psutil\nx = psutil.virtual_memory().percent > 85\n",        # a share, not a quantity
    "import psutil\nx = psutil.disk_usage('/').total < 20\n",
    "total_gb = 20\n",                                                   # given, not compared
    "x = 'total_gb < 20'\n",
])
def test_nothing_else_is_a_bound_on_memory(source):
    assert memory_bounds(source) == []


# How the four modules spelled it on 2026-12-28, and every other way round a search for that text.
_AS_KEPT = ("import psutil\nsmall = False\n"
            "if psutil.virtual_memory().total < 20 * 1024 ** 3:  # < 20GB\n    small = True\n")


@pytest.mark.parametrize("source, lines", [
    (_AS_KEPT, [3]),
    ("x = total < 20 << 30\n", [1]),
    ("x = total < 21474836480\n", [1]),
    ("x = total < 21_474_836_480\n", [1]),
    ("x = total < 0x500000000\n", [1]),
    ("x = total < 20 * 1024 * 1024 * 1024\n", [1]),
    ("x = total < 1024 ** 3 * 20\n", [1]),
    ("x = total < 20 * (1 << 30)\n", [1]),
    ("x = total < 20 * 2 ** 30\n", [1]),
    ("x = total < 5 << 32\n", [1]),
    ("x = total < 20.0 * 1024 ** 3\n", [1]),
    ("x = total < 20 * 1024 ** 3.0\n", [1]),
    ("x = total < int(20 * 1024 ** 3)\n", [1]),
    ("x = total < 21474836479 + 1\n", [1]),
    ("x = total < (21 << 30) - (1 << 30)\n", [1]),
    ("x = total < (40 << 30) // 2\n", [1]),
    ("x = total < (20 << 31) >> 1\n", [1]),
    ("GB = 1024 ** 3\nx = total < 20 * GB\n", [2]),
    ("GIB: int = 1 << 30\nSMALL = 20 * GIB\n\ndef f(total):\n    return total < SMALL\n", [2, 5]),
    ("class Config:\n    LIMIT = 20 * 1024 ** 3\n", [2]),
    ("def f(total, limit=20 << 30):\n    return total < limit\n", [1]),
    ("if (small := 20 << 30) > total:\n    pass\n", [1]),
])
def test_the_guard_finds_the_literal_however_it_is_written(source, lines):
    assert ram_literals(source) == lines


@pytest.mark.parametrize("source", [
    "x = total < 16 * 1024 ** 3\n",
    "x = total < 20 * 1024 ** 2\n",
    "x = total < 20 * 1000 ** 3\n",
    "x = total < 21474836481\n",
    "x = 'under 20 * 1024 ** 3 bytes'\n",
    "x = 1  # 20 * 1024 ** 3\n",
    "GB = 1024 ** 3\nGB = 1000 ** 3\nx = total < 20 * GB\n",            # bound twice: not one number
    "GB = 1024 ** 3\nGB *= 2\nx = total < 20 * GB\n",
    "for GB in sizes:\n    x = total < 20 * GB\n",
    "x = total < 20 * gb()\n",
    "x = total < 20 * settings.gb\n",
])
def test_the_guard_leaves_every_other_number_alone(source):
    assert ram_literals(source) == []


@pytest.mark.parametrize("expression, value", [
    ("3 * 4", 12), ("1 + 2", 3), ("10 - 3", 7), ("9 >> 1", 4), ("7 // 2", 3), ("2 ** 10", 1024),
    ("1 << 79", 1 << 79), ("1 << 80", None), ("1 << 81", None), ("2 ** 81", None), ("2 ** -1", None),
    ("1 << 10 ** 9", None), ("2 ** 2 ** 2 ** 2 ** 2", None),            # never worked out: they come back at once
    ("7 // 0", None), ("1.5 << 2", None), ("True * 3", None), ("'a' * 3", None), ("4 / 2", None),
    ("(0 - (1 << 79)) * 2", None), ("0 - (1 << 79)", -(1 << 79)), ("1e300 ** 80", None), ("4 ** 0.5", 2.0),
])
def test_a_constant_expression_is_worked_out_within_bounds(expression, value):
    assert _folded(ast.parse(expression, mode="eval").body, {}) == value


@pytest.mark.parametrize("right, worked_out", [(-1, False), (0, True), (80, True), (81, False), (10 ** 9, False)])
def test_a_power_or_a_shift_is_worked_out_only_within_the_bits_a_size_of_ram_has(right, worked_out, monkeypatch):
    asked = []
    for op in (ast.Pow, ast.LShift):
        monkeypatch.setitem(memory_literals._FOLDS, op, lambda left, by: asked.append(by) or 1)
        assert memory_literals._applied(op, 2, right) == (1 if worked_out else None)
    assert asked == [right, right] * worked_out                      # past the bits: never even started


def test_the_old_search_for_one_spelling_would_have_passed_the_others():
    for source in ("x = total < 20 << 30\n", "GB = 1024 ** 3\nx = total < 20 * GB\n"):
        assert "20 * 1024 ** 3" not in source and ram_literals(source) != []


# -- no default leans toward a cloud that is switched off ---------------------------------------------
# The switch itself (cloud.gcp.enabled, backend/core/cloud_switch.py) is tests/core/test_cloud_switch.py's.

@pytest.mark.parametrize("policy, cloud_first, hands_off", [
    (True, False, True), (True, True, False), (False, False, False), (False, True, False),
])
def test_tight_memory_hands_the_ml_to_a_cloud_only_where_the_policy_has_one(policy, cloud_first, hands_off, monkeypatch):
    from backend.voice_unlock.ml_engine_registry import MLConfig
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: policy)
    monkeypatch.setattr(MLConfig, "CLOUD_FIRST_MODE", cloud_first)
    assert MLConfig.hands_off_to_cloud() is hands_off


def test_tight_memory_and_no_cloud_in_the_policy_load_this_boots_engines_here(monkeypatch):
    from backend.voice_unlock import ml_engine_registry as mer
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: False)
    monkeypatch.setattr(mer.MLEngineRegistry, "_instance", None)     # one per process: this test's is not left behind
    monkeypatch.setattr(mer.MLConfig, "SKIP_PREWARM", False)
    monkeypatch.setattr(mer.MLConfig, "CLOUD_FIRST_MODE", False)
    monkeypatch.setattr(mer.MLConfig, "check_memory_pressure", classmethod(lambda cls: (True, 2.5, "Low RAM")))
    registry, did = mer.MLEngineRegistry(), []

    async def a_cloud(*a, **k):
        raise AssertionError("a cloud was reached for")

    async def here(timeout):
        did.append("here")
    for name in ("_activate_cloud_routing", "_verify_cloud_backend_ready", "_fallback_to_local_ecapa"):
        monkeypatch.setattr(registry, name, a_cloud)
    monkeypatch.setattr(registry, "_prewarm_parallel", here)
    monkeypatch.setattr(registry, "_prewarm_sequential", here)
    status = run(registry.prewarm_all_blocking(startup_decision=None))
    assert did == ["here"] and status.prewarm_completed


@pytest.mark.parametrize("policy", [False, True])
def test_a_thrash_offload_goes_no_further_than_the_policy(policy, monkeypatch, caplog):
    from backend.intelligence import unified_model_serving as ums
    monkeypatch.setattr(cloud_switch, "gcp_enabled", lambda: policy)
    serving = object.__new__(ums.UnifiedModelServing)                    # nothing built: its first reach is missing
    serving.logger = logging.getLogger("k1.thrash")
    offload = serving._trigger_gcp_offload_from_thrash(reason="mmap_thrash_emergency")
    if policy:
        with pytest.raises(AttributeError):
            run(offload)
        return
    with caplog.at_level(logging.INFO, logger="k1.thrash"):
        run(offload)
    assert "cloud.gcp.enabled is false" in caplog.text


@pytest.mark.parametrize("tiers, moved", [
    (["constrained"] * 5, []),                                     # tight is not critical, on any machine
    (["critical", "constrained", "critical"], []),                 # two critical readings of the three asked
    (["critical", "emergency", "critical"], ["mq_tier_critical"]),
    (["CRITICAL", "elevated", "Emergency", "critical"], ["mq_tier_critical"]),
    (["unheard_of"] * 5, []),
])
def test_only_critical_readings_count_toward_a_gcp_vm_and_as_many_as_the_knob_asks(tiers, moved, monkeypatch):
    from backend.core import gcp_hybrid_prime_router as router_mod
    monkeypatch.setattr(router_mod, "GCP_TRIGGER_READINGS_REQUIRED", 3)
    router = object.__new__(router_mod.GCPHybridPrimeRouter)
    router._running, router._vm_provisioning_enabled, router._gcp_permanently_unavailable = True, True, False
    router._vm_lifecycle_state, router._trigger_readings = router_mod.VMLifecycleState.IDLE, []
    router.logger, said = logging.getLogger("k1.router"), []
    router._transition_vm_lifecycle = lambda state, why: said.append((state, why))
    heard = router._build_memory_tier_change_callback()
    for tier in tiers:
        run(heard(types.SimpleNamespace(value="optimal"), types.SimpleNamespace(value=tier)))
    assert said[:1] == [(router_mod.VMLifecycleState.TRIGGERING, why) for why in moved]
    assert len(router._trigger_readings) == sum(tier.lower() in ("critical", "emergency") for tier in tiers)


def _defaults(source: str, knob: str) -> List[Any]:
    """What every ``getenv(knob, default)`` of *source* gives as its default (None: not a plain word)."""
    calls = [node for node in ast.walk(ast.parse(source)) if _called(node) == "getenv" and len(node.args) == 2]
    return [node.args[1].value if isinstance(node.args[1], ast.Constant) else None
            for node in calls if getattr(node.args[0], "value", None) == knob]


@pytest.mark.parametrize("path, knob, default", [
    ("backend/voice_unlock/ml_engine_registry.py", "JARVIS_CLOUD_FIRST_ML", "false"),
    ("backend/intelligence/unified_model_serving.py", "JARVIS_THRASH_EMERGENCY_EVENTS_BEFORE_OFFLOAD", "2"),
    ("backend/core/gcp_hybrid_prime_router.py", "GCP_TRIGGER_READINGS_REQUIRED", "3"),
])
def test_a_cloud_knob_has_one_written_default_and_not_the_one_that_reaches_for_the_cloud_first(path, knob, default):
    assert _defaults((REPO / path).read_text(encoding="utf-8"), knob) == [default]
