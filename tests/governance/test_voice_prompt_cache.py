"""The voice brains' prompts are a long fixed front and a tail that changes
every call; the front is marked for DoubleWord's prompt cache -- learned, not
declared. Measured 2026-11-14: DeepSeek-V4.1-Flash cached nothing on its own
and the whole prefix once it carried cache_control (4,440 of 4,440 tokens
through the real lane, from the fourth call of a kind)."""
from __future__ import annotations

import pytest

from backend.core.ouroboros.governance import doubleword_provider as dw
from backend.core.ouroboros.governance import dw_cache_economics as ce

FRONT = "You are JARVIS.\nYou can:\n- open apps\n- send messages\n"


def prompt(minute: int, notes: str = "") -> str:
    return FRONT + f"\nIt is now 7:{minute}." + notes


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ce.reset_stable_prefix_learner()
    ce.reset_default_tracker()
    monkeypatch.delenv("JARVIS_DW_PROMPT_CACHE_ENABLED", raising=False)
    yield
    ce.reset_stable_prefix_learner()
    ce.reset_default_tracker()


def test_the_stable_front_is_learned_from_one_call_to_the_next():
    learner = ce.StablePrefixLearner()
    assert learner.stable_prefix("turn", prompt(41)) == ""                        # nothing to compare with
    assert learner.stable_prefix("turn", prompt(41, "\nNotes: a")) == FRONT + "\n"  # cut at a line, before the clock
    assert learner.stable_prefix("turn", prompt(42)) == FRONT + "\n"              # it stands
    assert learner.stable_prefix("hands", prompt(42)) == ""                       # another kind learns its own
    changed = "You are JARVIS, updated.\n" + prompt(43)
    assert learner.stable_prefix("turn", changed) == ""                           # no longer its front: learned again
    assert learner.stable_prefix("turn", changed.replace("7:43", "7:44")).startswith("You are JARVIS, updated.\n")


def test_two_prompts_identical_to_the_end_are_all_stable():
    learner = ce.StablePrefixLearner()
    learner.stable_prefix("k", "same\ntext")
    assert learner.stable_prefix("k", "same\ntext") == "same\ntext"


def test_kinds_are_bounded(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_STABLE_PREFIX_KEYS", "4")
    learner = ce.StablePrefixLearner()
    for n in range(10):
        learner.stable_prefix(f"kind-{n}", "x\ny")
    assert len(learner._seen) == 4


def _system(messages):
    return messages[0]["content"]


def test_the_front_is_marked_once_it_has_repeated_and_the_text_is_unchanged():
    def call(minute):
        return dw.dw_cache_stable_system([{"role": "system", "content": prompt(minute)},
                                          {"role": "user", "content": "hi"}], kind="m|fast-turn")
    assert _system(call(41)) == prompt(41)                       # first of its kind
    assert _system(call(42)) == prompt(42)                       # front known; its reuse not yet seen
    shaped = call(43)
    blocks = _system(shaped)
    assert blocks[0]["text"] == FRONT + "\n" and blocks[0]["cache_control"]["type"] == "ephemeral"
    assert "cache_control" not in blocks[1] and blocks[1]["text"] == "It is now 7:43."
    assert "".join(b["text"] for b in blocks) == prompt(43)      # byte-identical
    assert shaped[1] == {"role": "user", "content": "hi"}


def test_nothing_is_marked_when_caching_is_off_or_the_messages_are_not_the_expected_shape(monkeypatch):
    msgs = [{"role": "system", "content": prompt(1)}]
    for _ in range(3):
        dw.dw_cache_stable_system(msgs, kind="k")
    monkeypatch.setenv("JARVIS_DW_PROMPT_CACHE_ENABLED", "false")
    assert dw.dw_cache_stable_system(msgs, kind="k") is msgs
    monkeypatch.delenv("JARVIS_DW_PROMPT_CACHE_ENABLED")
    for odd in ([], None, [{"role": "user", "content": "x"}], [{"role": "system", "content": [{"type": "text", "text": "x"}]}]):
        assert dw.dw_cache_stable_system(odd, kind="k") is odd


def test_the_voice_lane_marks_every_call_by_kind():
    import inspect

    from backend.core import voice_brain_lane as lane

    source = inspect.getsource(lane.stream)
    assert "dw_cache_stable_system(messages, kind=" in source and "rstrip('0123456789-')" in source
