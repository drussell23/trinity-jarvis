"""The pieces under safe activation (report item #8).

The cycle itself is pinned in test_training_handoff.py. Here: a measurement
is of the model it names, the cycle may measure inside its own lease, the
gate's instrument is found or its absence said, and an incumbent's recorded
run is only reused for the very same incumbent.
"""
from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

import pytest

from backend.core.ouroboros.governance.observability import heldout_benchmark as hb
from backend.core.ouroboros.governance.observability import training_handoff as th


def test_the_evaluation_client_asks_for_the_model_the_scope_names(monkeypatch):
    """Measuring a trial must score the trial, not JARVIS_LOCAL_MODEL_NAME."""
    from backend.core.ouroboros.governance import local_inference_director as lid
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", "qwen3-coder-ov:30b")
    made = []

    class Client:
        def __init__(self, config):
            made.append(config.model_name)

        async def aclose(self):
            pass

    async def http(*_a, **_k):
        return {}
    monkeypatch.setattr(lid, "LocalPrimeClient", Client)
    monkeypatch.setattr(th, "_http", http)

    async def go():
        async with th.evaluation_scope("qwen3-coder-ov:30b-trial", ttl_s=5):
            pass
    asyncio.run(go())
    assert made == ["qwen3-coder-ov:30b-trial"]


_IDENT = {"engine": {"name": "J-Prime"}, "adapter": {"version": "v2", "source": "registry:v2"}}


def test_a_cycle_may_measure_inside_its_own_lease_and_nothing_else_may():
    common = dict(organism_pid=None, cycle_running=True, lease_state="serving", expect_version="v2")
    assert "training cycle" in hb.arm_refusal(hb.ARM_ADAPTER, _IDENT, **common)
    assert hb.arm_refusal(hb.ARM_ADAPTER, _IDENT, within_cycle=True, **common) is None
    # the rest of the refusals still hold inside the cycle
    assert "expected adapter" in hb.arm_refusal(hb.ARM_ADAPTER, _IDENT, within_cycle=True,
                                                **{**common, "expect_version": "v3"})


def test_the_task_set_is_the_declared_one_else_the_newest_else_none(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_BENCHMARK_DIR", str(tmp_path))
    monkeypatch.delenv("JARVIS_BENCHMARK_TASKSET", raising=False)
    assert hb.current_taskset() is None
    old, new = tmp_path / "taskset-aaa.jsonl", tmp_path / "taskset-bbb.jsonl"
    old.write_text("{}")
    new.write_text("{}")
    os.utime(old, (time.time() - 100, time.time() - 100))
    assert hb.current_taskset() == new
    monkeypatch.setenv("JARVIS_BENCHMARK_TASKSET", str(old))
    assert hb.current_taskset() == old
    monkeypatch.setenv("JARVIS_BENCHMARK_TASKSET", str(tmp_path / "gone.jsonl"))
    assert hb.current_taskset() is None


def test_the_holdout_names_every_op_and_prompt_and_is_written_whole(tmp_path):
    import hashlib
    import json
    env = th._write_holdout(tmp_path, [{"prompt": "p1", "op_id": "op-1"}, {"prompt": "p2", "op_id": ""},
                                       {"prompt": "p1", "op_id": "op-1"}])
    data = json.loads(Path(env["REACTOR_GRPO_HOLDOUT_PATH"]).read_text())
    assert data["op_ids"] == ["op-1"]
    assert data["prompt_sha256"] == sorted({hashlib.sha256(b"p1").hexdigest(), hashlib.sha256(b"p2").hexdigest()})
    assert not list(tmp_path.glob(".*.tmp"))


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_LOCAL_MODEL_NAME", "qwen3-coder-ov:30b")
    taskset = tmp_path / "taskset-fp.jsonl"
    taskset.write_text("{}")
    monkeypatch.setattr(hb, "current_taskset", lambda: taskset)
    monkeypatch.setattr(hb, "load_taskset", lambda p: ({"fingerprint": "fp"}, []))
    runs = []
    monkeypatch.setattr(hb, "latest_runs", lambda fp, adapter=None: list(runs))
    measured = []

    async def run(taskset, **kw):
        measured.append(kw)
        return {"measured": True, **kw}
    monkeypatch.setattr(hb, "run", run)
    import backend.core.ouroboros.governance.served_identity as si
    serving = {"version": "v1"}
    monkeypatch.setattr(si, "resolve", lambda **kw: {"adapter": dict(serving)})
    monkeypatch.setattr(th, "_record", lambda *a, **k: None)
    return runs, measured, serving


def _incumbent():
    return asyncio.run(th._capability_baseline(th.Cycle(run_id="r", trigger="t", model="qwen3-coder-ov:30b")))


def test_a_recorded_run_of_the_same_incumbent_is_reused(recorded):
    runs, measured, _ = recorded
    runs.append({"arm": "adapter", "adapter": "v1", "model": "qwen3-coder-ov:30b", "id": "kept"})
    assert _incumbent()["id"] == "kept" and not measured


@pytest.mark.parametrize("run", [
    {"arm": "adapter", "adapter": "v0", "model": "qwen3-coder-ov:30b"},     # another version
    {"arm": "adapter", "adapter": "v1", "model": "other:7b"},               # another model
    {"arm": "control", "adapter": "", "model": "qwen3-coder-ov:30b"},       # another arm
])
def test_any_other_run_is_not_the_incumbents_and_it_is_measured(recorded, run):
    runs, measured, _ = recorded
    runs.append(run)
    got = _incumbent()
    assert got["measured"] and measured[0]["expect_version"] == "v1" and measured[0]["within_cycle"]


def test_an_incumbent_with_no_adapter_is_the_control_arm(recorded):
    _, measured, serving = recorded
    serving["version"] = ""
    _incumbent()
    assert measured[0]["arm"] == hb.ARM_CONTROL


def test_no_task_set_is_no_incumbent_run(recorded, monkeypatch):
    monkeypatch.setattr(hb, "current_taskset", lambda: None)
    assert _incumbent() is None
