"""The embedder's numbers come from the policy, and a bad block means no embedder."""
from __future__ import annotations

import copy

import pytest

from backend.core import policy_file
from backend.core.embedder import policy as ep


@pytest.fixture
def block():
    return copy.deepcopy(dict(policy_file.section("embedder")))


def _set(block, where, value):
    *path, last = where.split(".")
    for part in path:
        block = block[part]
    block[last] = value


def test_the_shipped_block_is_sound(block):
    found = ep.parse(block)
    assert found.how == {"model_id": "BAAI/bge-small-en-v1.5", "dim": 384, "normalized": True,
                         "max_tokens": 512, "pooling": "cls"}
    assert found.timeout_ms["interactive"] < found.timeout_ms["background"]


@pytest.mark.parametrize("where", [
    "space.dim", "space.max_tokens", "idle_unload_s", "start_timeout_s", "handshake_timeout_s", "stop_grace_s", "link.reconnect_base_s",
    "link.reconnect_cap_s", "link.heartbeat_s", "restart.base_s", "restart.cap_s", "restart.limit",
    "restart.window_s", "lanes.interactive.timeout_ms",
    "lanes.background.timeout_ms", "background_slice_ms", "max_batch_size", "max_batch_tokens",
    "max_frame_bytes", "cache_bytes", "max_terminations"])
@pytest.mark.parametrize("bad", [0, -1, True, "5", None, float("nan"), float("inf")])
def test_a_number_that_is_not_above_zero_is_named(block, where, bad):
    _set(block, where, bad)
    with pytest.raises(ValueError, match=where.split(".")[-1]):
        ep.parse(block)


def test_ending_background_work_at_once_is_a_choice(block):
    block["terminate_over_ms"] = 0
    assert ep.parse(block).terminate_over_ms == 0
    block["terminate_over_ms"] = -1
    with pytest.raises(ValueError, match="terminate_over_ms"):
        ep.parse(block)


@pytest.mark.parametrize("where", ["max_batch_size", "max_batch_tokens", "space.dim", "restart.limit"])
def test_a_count_is_a_whole_number(block, where):
    _set(block, where, 1.5)
    with pytest.raises(ValueError, match=where.split(".")[-1]):
        ep.parse(block)


@pytest.mark.parametrize("where, bad", [("space.model_id", ""), ("space.pooling", "max"),
                                        ("space.normalized", "yes"), ("space", None), ("lanes", 3)])
def test_a_malformed_space_or_lane_is_refused(block, where, bad):
    _set(block, where, bad)
    with pytest.raises(ValueError):
        ep.parse(block)


def test_the_longest_text_must_fit_in_one_batch(block):
    block["max_batch_tokens"] = block["space"]["max_tokens"] - 1
    with pytest.raises(ValueError, match="max_batch_tokens"):
        ep.parse(block)
    block["max_batch_tokens"] += 1
    ep.parse(block)


def test_off_and_unsound_are_both_no_embedder_and_only_the_second_is_said(block, monkeypatch, caplog):
    monkeypatch.setattr(ep, "_said", False)
    monkeypatch.setattr(policy_file, "section", lambda _name: {**block, "enabled": False})
    assert ep.current() is None and not caplog.records
    monkeypatch.setattr(policy_file, "section", lambda _name: {"enabled": True})
    assert ep.current() is None and ep.current() is None
    assert len(caplog.records) == 1
    monkeypatch.setattr(policy_file, "section", lambda _name: block)
    assert ep.current() == ep.parse(block)


@pytest.mark.parametrize("word", ["yes", 1, None])
def test_only_true_turns_it_on(block, monkeypatch, word):
    monkeypatch.setattr(policy_file, "section", lambda _name: {**block, "enabled": word})
    assert ep.current() is None
