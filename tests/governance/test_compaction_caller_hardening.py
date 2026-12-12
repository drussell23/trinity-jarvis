"""The compaction caller's breaker, gate and shadow run (paper §114.8 defect 15).

Three faults, each pinned by behaviour:

* the module-level breaker never closed again in a long-lived process: three
  bad calls turned the caller off until restart. It is now half-open after
  ``compaction_caller.breaker_cooldown_s`` (policy): one probe call, whose
  success closes it and whose failure re-opens it;
* a summary naming invented files passed the anti-hallucination gate when the
  model left both reference arrays empty. Every file or path the summary
  names must now be in the input;
* shadow mode awaited the model call on the compaction's critical path. It
  now runs as a background task, at most ``shadow_max_inflight`` at once.

Every provider here is a fake; nothing is sent anywhere.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from backend.core.ouroboros.governance import compaction_caller as cc
from backend.core.ouroboros.governance.context_compaction import CompactionConfig, ContextCompactor
from backend.core.ouroboros.governance.doubleword_provider import CompleteSyncResult

_ENTRIES: List[Dict[str, Any]] = [
    {"op_id": "op-001", "phase": "GENERATE", "type": "model_call"},
    {"op_id": "op-002", "phase": "APPLY", "type": "change_engine"},
]
_GOOD = json.dumps({"summary": "two calls across GENERATE/APPLY", "referenced_keys": [],
                    "referenced_phases": []})


class Provider:
    def __init__(self, *, content: str = _GOOD, fail: bool = False,
                 gate: Optional[asyncio.Event] = None) -> None:
        self.content, self.fail, self.gate = content, fail, gate
        self.calls = 0

    async def complete_sync(self, **kwargs: Any) -> CompleteSyncResult:
        self.calls += 1
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise asyncio.TimeoutError()
        return CompleteSyncResult(content=self.content, input_tokens=1, output_tokens=1,
                                  cost_usd=0.0, latency_s=0.01, model=kwargs.get("model") or "m")


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    cc.reset_session_state()
    monkeypatch.setattr(cc, "_refusal_said", False, raising=False)
    monkeypatch.setattr(cc.CompactionCallerStrategy, "_resolve_model", lambda self: "fake/model")
    yield
    cc.reset_session_state()


@pytest.fixture
def clock(monkeypatch) -> Clock:
    c = Clock()
    monkeypatch.setattr(cc, "time", SimpleNamespace(monotonic=c.monotonic, time=time.time))
    return c


def _strategy(provider: Provider, mode: str = "live") -> cc.CompactionCallerStrategy:
    cfg = cc.CompactionCallerConfig(enabled=True, mode=mode, timeout_s=1.0, max_tokens=64,
                                    max_session_failures=3)
    return cc.CompactionCallerStrategy(provider, config=cfg)


def _cooldown() -> float:
    policy = cc.caller_policy()
    assert policy is not None, "brain_selection_policy.yaml holds a valid compaction_caller section"
    return policy.breaker_cooldown_s


async def _open_breaker(provider: Provider) -> cc.CompactionCallerStrategy:
    strategy = _strategy(provider)
    for _ in range(3):
        await strategy.summarize(_ENTRIES, "det")
    assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    return strategy


# --------------------------------------------------------------------------- the breaker

@pytest.mark.asyncio
async def test_an_open_breaker_lets_one_probe_through_after_the_cooldown_and_closes_on_success(clock):
    provider = Provider(fail=True)
    strategy = await _open_breaker(provider)
    sent = provider.calls
    clock.now += _cooldown() - 1
    assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    assert provider.calls == sent

    clock.now += 1
    provider.fail = False
    assert (await strategy.summarize(_ENTRIES, "det")).accepted
    assert provider.calls == sent + 1
    assert (await strategy.summarize(_ENTRIES, "det")).accepted       # closed: calls flow again
    assert provider.calls == sent + 2


@pytest.mark.asyncio
async def test_a_failed_probe_reopens_the_breaker_for_another_cooldown(clock):
    provider = Provider(fail=True)
    strategy = await _open_breaker(provider)
    clock.now += _cooldown()
    sent = provider.calls
    assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "timeout"
    assert provider.calls == sent + 1
    assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    clock.now += _cooldown() - 1
    assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    assert provider.calls == sent + 1
    clock.now += 1
    await strategy.summarize(_ENTRIES, "det")
    assert provider.calls == sent + 2


@pytest.mark.asyncio
async def test_after_a_successful_probe_calls_flow_side_by_side_again(clock):
    provider = Provider(fail=True)
    strategy = await _open_breaker(provider)
    clock.now += _cooldown()
    provider.fail = False
    assert (await strategy.summarize(_ENTRIES, "det")).accepted
    sent, provider.gate = provider.calls, asyncio.Event()
    first = asyncio.ensure_future(strategy.summarize(_ENTRIES, "det"))
    second = asyncio.ensure_future(strategy.summarize(_ENTRIES, "det"))
    await asyncio.sleep(0)
    assert provider.calls == sent + 2                                  # closed, not one probe at a time
    provider.gate.set()
    assert all(r.accepted for r in await asyncio.gather(first, second))


@pytest.mark.asyncio
async def test_a_failed_probe_reopens_the_shared_breaker_whatever_the_callers_threshold(clock):
    """The breaker is per process: a caller allowing more failures still re-opens it."""
    provider = Provider(fail=True)
    await _open_breaker(provider)
    clock.now += _cooldown()
    lenient = cc.CompactionCallerStrategy(provider, config=cc.CompactionCallerConfig(
        enabled=True, mode="live", timeout_s=1.0, max_tokens=64, max_session_failures=50))
    provider.gate = asyncio.Event()
    probe = asyncio.ensure_future(lenient.summarize(_ENTRIES, "det"))
    await asyncio.sleep(0)
    clock.now += _cooldown() - 1                     # a slow probe: the cooldown runs from its failure
    provider.gate.set()
    assert (await probe).rejection_reason == "timeout"
    clock.now += 2
    sent = provider.calls
    assert (await lenient.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    assert provider.calls == sent


@pytest.mark.asyncio
async def test_only_one_probe_is_out_at_a_time(clock):
    provider = Provider(fail=True)
    strategy = await _open_breaker(provider)
    clock.now += _cooldown()
    provider.fail, provider.gate = False, asyncio.Event()
    sent = provider.calls
    probe = asyncio.ensure_future(strategy.summarize(_ENTRIES, "det"))
    await asyncio.sleep(0)
    second = await strategy.summarize(_ENTRIES, "det")
    assert second.rejection_reason == "breaker_open" and provider.calls == sent + 1
    provider.gate.set()
    assert (await probe).accepted


@pytest.mark.asyncio
async def test_without_a_valid_policy_an_open_breaker_stays_open_and_says_so_once(clock, monkeypatch, caplog):
    provider = Provider(fail=True)
    strategy = await _open_breaker(provider)
    from backend.core import policy_file

    def missing(name: str) -> Dict[str, Any]:
        raise KeyError(name)
    monkeypatch.setattr(policy_file, "section", missing)
    caplog.set_level(logging.WARNING)
    clock.now += 10 ** 9
    sent = provider.calls
    for _ in range(3):
        assert (await strategy.summarize(_ENTRIES, "det")).rejection_reason == "breaker_open"
    assert provider.calls == sent
    said = [r for r in caplog.records if cc.POLICY_SECTION in r.getMessage()]
    assert len(said) == 1


@pytest.mark.parametrize("bad", [{"breaker_cooldown_s": 0, "shadow_max_inflight": 2},
                                 {"breaker_cooldown_s": 300, "shadow_max_inflight": 0},
                                 {"breaker_cooldown_s": 300, "shadow_max_inflight": True},
                                 {"breaker_cooldown_s": 300}])
def test_an_invalid_policy_section_is_refused(monkeypatch, bad):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: dict(bad))
    assert cc.caller_policy() is None


# --------------------------------------------------------------------------- the gate

def _verdict(summary: str, entries: List[Dict[str, Any]] = _ENTRIES) -> Any:
    keys, phases, prompt = cc.CompactionCallerStrategy._build_prompt(None, entries)  # type: ignore[arg-type]
    raw = json.dumps({"summary": summary, "referenced_keys": [], "referenced_phases": []})
    return cc._parse_and_validate(raw_content=raw, input_keys=keys, input_phases=phases, input_text=prompt)


@pytest.mark.parametrize("summary", [
    "Edited backend/foo/bar.py::invented_fn and op-XYZ failed in APPLY",
    "the fix touched setup.py",
    "GENERATE/VALIDATE ran",                 # VALIDATE was never sent
])
def test_a_summary_naming_a_file_the_input_lacks_is_rejected_with_empty_arrays(summary):
    result = _verdict(summary)
    assert not result.ok and result.reason.startswith("hallucinated_file:")


@pytest.mark.parametrize("summary", ["two calls across GENERATE/APPLY", "op-001 then op-002, no files"])
def test_a_summary_grounded_in_the_input_passes(summary):
    assert _verdict(summary).ok


def test_a_path_the_input_carries_may_be_named():
    entries = [{"id": "backend/core/x.py"}]   # the key sent is id=backend/core/x.py
    assert _verdict("applied backend/core/x.py", entries).ok
    assert not _verdict("applied backend/core/y.py", entries).ok


@pytest.mark.asyncio
async def test_the_strategy_grounds_the_summary_in_everything_it_sent():
    """The entry types are sent too: a summary built from them is grounded."""
    ok = json.dumps({"summary": "model_call/change_engine pair", "referenced_keys": [], "referenced_phases": []})
    assert (await _strategy(Provider(content=ok)).summarize(_ENTRIES, "det")).accepted


@pytest.mark.asyncio
async def test_live_mode_keeps_the_deterministic_summary_when_the_model_invents_a_file():
    bad = json.dumps({"summary": "fixed backend/made_up.py", "referenced_keys": [], "referenced_phases": []})
    strategy = _strategy(Provider(content=bad))
    result = await strategy.summarize(_ENTRIES, "det")
    assert not result.accepted and result.summary is None


# --------------------------------------------------------------------------- the shadow run

def _dialogue(n: int) -> List[Dict[str, Any]]:
    return [{"op_id": f"op-{i:03d}", "phase": "GENERATE", "type": "model_call"} for i in range(n)]


@pytest.mark.asyncio
async def test_shadow_mode_never_holds_the_compaction_and_is_bounded():
    gate = asyncio.Event()
    provider = Provider(gate=gate)
    compactor = ContextCompactor(semantic_strategy=_strategy(provider, mode="shadow"))
    cfg = CompactionConfig(max_context_entries=3, preserve_count=2, preserve_patterns=())
    bound = cc.caller_policy().shadow_max_inflight
    runs = bound + 3
    for _ in range(runs):
        result = await asyncio.wait_for(compactor.compact(_dialogue(10), config=cfg), timeout=1.0)
        assert result.summary.startswith("Compacted 8 entries")
    await asyncio.sleep(0)
    assert provider.calls == bound
    assert compactor.shadow_skipped == runs - bound
    gate.set()
    await compactor.drain_shadow()
    assert compactor.shadow_skipped == runs - bound and provider.calls == bound


@pytest.mark.asyncio
async def test_without_a_valid_policy_no_shadow_run_starts_and_the_compaction_goes_on(monkeypatch):
    from backend.core import policy_file

    def missing(name: str) -> Dict[str, Any]:
        raise KeyError(name)
    monkeypatch.setattr(policy_file, "section", missing)
    provider = Provider()
    compactor = ContextCompactor(semantic_strategy=_strategy(provider, mode="shadow"))
    cfg = CompactionConfig(max_context_entries=3, preserve_count=2, preserve_patterns=())
    result = await compactor.compact(_dialogue(6), config=cfg)
    await compactor.drain_shadow()
    assert result.summary.startswith("Compacted 4 entries") and provider.calls == 0


@pytest.mark.asyncio
async def test_a_shadow_run_that_raises_never_reaches_the_compaction():
    class Raising:
        enabled, mode = True, "shadow"

        async def summarize(self, entries: Any, det: str) -> Any:
            raise RuntimeError("boom")
    compactor = ContextCompactor(semantic_strategy=Raising())
    cfg = CompactionConfig(max_context_entries=3, preserve_count=2, preserve_patterns=())
    result = await compactor.compact(_dialogue(6), config=cfg)
    await compactor.drain_shadow()
    assert result.summary.startswith("Compacted 4 entries")
