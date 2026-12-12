"""Every paid call leaves through one seam, and every model is named in one place.

Read from the source (``tests/paid_egress.py``): a Claude or DoubleWord model
id written into the assistant's code, a provider client built directly, a
provider's API-key variable or API host named in code -- each a path round
the switches, the price table, the spend ledger and the redactor
(``voice_brain_lane.paid_call``). What was there when the guard began is its
baseline; nothing new may be added and no count may rise.
"""
from __future__ import annotations

import pytest

from tests import paid_egress as pe


def test_no_file_reaches_a_paid_provider_more_than_it_did():
    base = pe.load_baseline()
    grown = []
    for rel, kinds in pe.scan().items():
        for kind, n in kinds.items():
            allowed = base.get(rel, {}).get(kind, 0)
            if n > allowed:
                grown.append(f"{rel}: {kind} {n} (was {allowed})")
    assert grown == [], (
        "new paths to a paid provider outside voice_brain_lane.paid_call, or model ids outside "
        "brain_selection_policy.yaml:\n  " + "\n  ".join(grown))


def test_the_baseline_only_ever_comes_down():
    """A count that fell is lowered in the baseline at once, so it cannot climb back."""
    found = pe.scan()
    stale = [f"{rel}: {kind} {n} -> {found.get(rel, {}).get(kind, 0)}"
             for rel, kinds in pe.load_baseline().items() for kind, n in kinds.items()
             if found.get(rel, {}).get(kind, 0) < n]
    assert stale == [], "run `python -m tests.paid_egress --tighten`:\n  " + "\n  ".join(stale)


def test_the_baseline_names_only_known_kinds_and_positive_counts():
    for rel, kinds in pe.load_baseline().items():
        assert set(kinds) <= set(pe.KINDS) and all(isinstance(n, int) and n > 0 for n in kinds.values()), rel


@pytest.mark.parametrize("source, kind", [
    ('MODEL = "claude-sonnet-4-20250514"', "model_id"),
    ('m = "claude-haiku-5-5"', "model_id"),
    ('m = "deepseek-ai/DeepSeek-V4.1-Flash"', "model_id"),
    ('m = "Qwen/Qwen3.6-35B-A3B-FP8"', "model_id"),
    ("client = anthropic.Anthropic(api_key=k)", "client"),
    ("client = AsyncAnthropic()", "client"),
    ("p = DoublewordProvider(api_key=k)", "client"),
    ('k = os.environ.get("ANTHROPIC_API_KEY")', "key_read"),
    ('k = os.getenv("DOUBLEWORD_API_KEY", "")', "key_read"),
    ('url = "https://api.anthropic.com/v1/messages"', "endpoint"),
])
def test_each_way_round_the_seam_is_seen(source, kind):
    assert pe.count_source(source)[kind] == 1


@pytest.mark.parametrize("source", [
    'def f():\n    """Calls claude-sonnet-4-20250514 via ANTHROPIC_API_KEY."""\n',   # a docstring is not code
    'note = "claude is a name"',
    'path = "backend/core/voice_brain_lane.py"',
    'provider = "claude"',                                                      # a lane name, not a model
])
def test_what_is_not_a_way_round_is_not_counted(source):
    assert sum(pe.count_source(source).values()) == 0


def test_the_seam_and_the_engine_are_outside_the_scope():
    assert not pe.in_scope("backend/core/voice_brain_lane.py")
    assert not pe.in_scope("backend/core/paid_prices.py")
    assert not pe.in_scope("backend/core/ouroboros/governance/providers.py")
    assert pe.in_scope("backend/vision/lean_loop.py") and pe.in_scope("unified_supervisor.py")


def test_the_paid_lane_authority_names_exactly_one_key_variable_per_lane_and_nothing_else():
    """It is the one place a lane's key variable is named (``PaidLane``);
    that is all the ratchet lets it name. A model id, a client or a host
    there still counts, and so would a key variable beyond the lanes'."""
    from backend.core import paid_lanes
    source = (pe.ROOT / pe.KEY_AUTHORITY).read_text(encoding="utf-8")
    counts = pe.count_source(source)
    assert counts["key_read"] == len(paid_lanes.PAID_LANES)
    assert not {k: n for k, n in counts.items() if k != "key_read" and n}
    assert pe.KEY_AUTHORITY not in pe.scan()
