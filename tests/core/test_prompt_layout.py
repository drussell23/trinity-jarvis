"""A brain's prompt is three tiers -- what never changes, what stands for a
while, what is of this moment -- so the first two are the same bytes from one
call to the next and are read from the provider's prompt cache
(``backend.core.prompt_layout``).

Audited 2026-11-23: the stable front used to be LEARNED by comparing a prompt
with the one before it. That took three or four calls of every process (five
of nine fast-brain calls after a boot read nothing), could run into the
clock, and never saw a second tier; the hands' front was under the size the
provider caches at all (~870 tokens; measured floor between ~740 and ~1,540).
"""
from __future__ import annotations

import ast
import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import prompt_layout as pl  # noqa: E402
from backend.core.ouroboros.governance import doubleword_provider as dw  # noqa: E402
from backend.core.ouroboros.governance import dw_cache_economics as ce  # noqa: E402

CORE = "You are JARVIS.\nYou can:\n- open apps\n- send messages"
FACTS = "What you know about the user:\n- they like mocha (they said so)"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    pl.reset()
    ce.reset_stable_prefix_learner()
    ce.reset_default_tracker()
    ce.reset_cache_floor_learner()
    for env in ("JARVIS_DW_PROMPT_CACHE_ENABLED", "JARVIS_DW_ACEE_ENABLED", "JARVIS_PROMPT_LAYOUT_KEPT"):
        monkeypatch.delenv(env, raising=False)
    yield
    pl.reset()
    ce.reset_stable_prefix_learner()
    ce.reset_default_tracker()
    ce.reset_cache_floor_learner()


def tail(minute: int, window: str = "Safari", said: str = "hello") -> str:
    return f"It is now 7:{minute:02d}.\n\nDesktop: {window} is in front.\n\nThey said: {said}"


def marked(content) -> list:
    return [bool(block.get("cache_control")) for block in content]


def system(messages) -> str:
    content = messages[0]["content"]
    return content if isinstance(content, str) else "".join(block["text"] for block in content)


def send(text: str, *, model: str = "m", tools=None):
    return dw.dw_cache_stable_system([{"role": "system", "content": text}, {"role": "user", "content": "x"}],
                                     kind=f"{model}|turn", model=model, tools=tools)


# -- the three tiers ----------------------------------------------------------------------------

def test_a_prompt_is_its_tiers_in_order_and_says_where_the_stable_ones_end():
    text = pl.compose(CORE, FACTS, tail(41))
    assert text == CORE + "\n\n" + FACTS + "\n\n" + tail(41)
    assert pl.declared(text) == (len(CORE), len(CORE) + 2 + len(FACTS))
    assert text[:pl.declared(text)[0]] == CORE                   # a tier's bytes never include what follows it
    assert text[:pl.declared(text)[1]] == CORE + "\n\n" + FACTS


def test_a_prompt_with_nothing_standing_has_one_stable_tier():
    text = pl.compose(CORE, "", tail(41))
    assert text == CORE + "\n\n" + tail(41) and pl.declared(text) == (len(CORE),)
    assert pl.compose(CORE) == CORE and pl.declared(CORE) == (len(CORE),)


def test_a_text_nobody_composed_declares_nothing():
    assert pl.declared("some other prompt") == () and pl.declared("") == () and pl.declared(None) == ()
    pl.compose(CORE, FACTS, tail(1))
    assert pl.declared(CORE + " and more on the same line") == ()            # no tier boundary follows the front
    assert pl.declared(CORE[:-1] + "!" + "\n\n" + FACTS) == ()               # changed on the way: not matched


def test_a_front_changed_inside_is_matched_only_up_to_the_change():
    text = pl.compose(CORE, FACTS, tail(1))
    scrubbed = text.replace("mocha", "[REDACTED]")                           # a secret taken out of the second tier
    assert pl.declared(scrubbed) == (len(CORE),)


def test_a_prompt_has_at_most_two_stable_tiers_the_longest_it_begins_with():
    """A front remembered for another prompt (this one's core alone, when it
    was once sent with nothing standing) is not a third cache point."""
    pl.compose(CORE, "", tail(1))                                            # the core, sent with nothing standing
    inner = pl.compose(CORE, FACTS, tail(2))
    outer = pl.compose(CORE + "\n\n" + FACTS, "And one more standing thing.", tail(3))
    assert pl.declared(inner) == (len(CORE), len(CORE) + 2 + len(FACTS))
    ends = pl.declared(outer)
    assert len(ends) == 2 and ends[0] == len(CORE) + 2 + len(FACTS) and outer[:ends[1]].endswith("standing thing.")


def test_an_empty_core_declares_nothing_and_loses_nothing():
    assert pl.compose("", FACTS, "now") == FACTS + "\n\nnow"
    assert pl.declared(FACTS + "\n\nnow") == ()


def test_only_so_many_fronts_are_remembered_the_oldest_forgotten_first(monkeypatch):
    monkeypatch.setenv("JARVIS_PROMPT_LAYOUT_KEPT", "4")
    texts = [pl.compose(f"core {n}", "", "t") for n in range(6)]
    assert pl.declared(texts[0]) == () and pl.declared(texts[1]) == ()
    assert pl.declared(texts[5]) == (len("core 5"),)
    pl.compose("core 2", "", "t")                                            # used again: kept
    pl.compose("core 9", "", "t")
    assert pl.declared(texts[2]) == (len("core 2"),) and pl.declared(texts[3]) == ()


def test_changing_the_clock_the_window_and_the_words_leaves_the_stable_tiers_identical():
    """The ratchet: SHA-256 of tools + each stable tier, across turns."""
    tools = pl.canonical([{"type": "function", "function": {"name": "delegate", "parameters": {"type": "object"}}}])
    first = pl.digests(pl.compose(CORE, FACTS, tail(41, "Safari", "open notes")), tools)
    later = pl.digests(pl.compose(CORE, FACTS, tail(59, "TextEdit", "what time is it")), tools)
    assert first == later and set(first) == {"core", "session"}
    assert first["core"] == hashlib.sha256(pl.tools_bytes(tools) + CORE.encode()).hexdigest()
    assert first["session"] == hashlib.sha256(pl.tools_bytes(tools) + (CORE + "\n\n" + FACTS).encode()).hexdigest()


def test_a_digest_that_changes_names_the_tier_that_changed():
    tools = [{"function": {"name": "a"}}]
    base = pl.digests(pl.compose(CORE, FACTS, tail(1)), tools)
    fact = pl.digests(pl.compose(CORE, FACTS + "\n- and tea (they said so)", tail(1)), tools)
    assert fact["core"] == base["core"] and fact["session"] != base["session"]
    core = pl.digests(pl.compose(CORE + "\n- lock the screen", FACTS, tail(1)), tools)
    assert core["core"] != base["core"] and core["session"] != base["session"]
    other_tools = pl.digests(pl.compose(CORE, FACTS, tail(1)), [{"function": {"name": "b"}}])
    assert other_tools["core"] != base["core"]                               # tools are ahead of everything
    assert pl.digests("not composed", tools) == {}


# -- tools in one canonical form ----------------------------------------------------------------

def test_the_same_tools_are_the_same_bytes_however_their_dicts_were_built():
    one = {"type": "function", "function": {"name": "t", "description": "d", "parameters": {
        "type": "object", "required": ["say"], "properties": {"say": {"type": "string", "description": "x"}}}}}
    other = {"function": {"parameters": {"properties": {"say": {"description": "x", "type": "string"}},
                                         "required": ["say"], "type": "object"}, "description": "d", "name": "t"},
             "type": "function"}
    assert json.dumps(one) != json.dumps(other)
    assert pl.tools_bytes(pl.canonical([one])) == pl.tools_bytes(pl.canonical([other]))


def test_the_order_of_a_calls_arguments_is_kept_because_a_model_writes_them_in_it():
    tool = {"function": {"name": "amend_task", "parameters": {"type": "object", "properties": {
        "say": {"type": "string"}, "change": {"type": "string"}}, "required": ["say", "change"]}}}
    out = pl.canonical([tool])[0]["function"]["parameters"]
    assert list(out["properties"]) == ["say", "change"] and out["required"] == ["say", "change"]
    assert list(out) == ["properties", "required", "type"]


def test_an_argument_that_is_itself_called_properties_is_a_schema_like_any_other():
    tool = {"function": {"parameters": {"properties": {"zeta": {"type": "string", "description": "z"},
                                                       "properties": {"type": "object", "description": "p",
                                                                      "properties": {"b": {}, "a": {}}}}}}}
    props = pl.canonical([tool])[0]["function"]["parameters"]["properties"]
    assert list(props) == ["zeta", "properties"]
    assert list(props["properties"]) == ["description", "properties", "type"]     # its keys: sorted
    assert list(props["properties"]["properties"]) == ["b", "a"]                  # its arguments: as given


def test_canonical_tools_are_a_copy_and_the_tools_order_is_kept():
    tools = [{"function": {"name": "b", "parameters": {"enum": ["y", "x"]}}}, {"function": {"name": "a"}}]
    out = pl.canonical(tools)
    assert [t["function"]["name"] for t in out] == ["b", "a"]
    assert out[0]["function"]["parameters"]["enum"] == ["y", "x"]            # a list means its order
    out[0]["function"]["name"] = "changed"
    assert tools[0]["function"]["name"] == "b"
    assert pl.canonical(None) == [] and pl.canonical(()) == []


def test_tools_that_come_and_go_follow_the_ones_every_call_offers():
    every = [{"function": {"name": "delegate"}}, {"function": {"name": "lock_screen"}}]
    resume = {"function": {"name": "resume_task"}}
    plain, paused = pl.stable_first(every), pl.stable_first(every, [resume])
    assert [t["function"]["name"] for t in paused] == ["delegate", "lock_screen", "resume_task"]
    assert pl.tools_bytes(paused)[:len(pl.tools_bytes(plain)) - 1] == pl.tools_bytes(plain)[:-1]   # the same front


# -- the lane marks the tiers it is told of -----------------------------------------------------

def test_a_tier_is_marked_from_the_call_its_reuse_is_first_seen_and_the_text_is_unchanged():
    first = send(pl.compose(CORE, FACTS, tail(41)))
    assert isinstance(first[0]["content"], str)                              # seen once: a write would not pay
    text = pl.compose(CORE, FACTS, tail(41, "TextEdit", "second"))           # the SAME minute: the clock is not learned in
    second = send(text)
    content = second[0]["content"]
    assert [b["text"] for b in content] == [CORE, "\n\n" + FACTS, "\n\n" + tail(41, "TextEdit", "second")]
    assert marked(content) == [True, True, False]
    assert system(second) == text and second[1] == {"role": "user", "content": "x"}
    assert content[0]["cache_control"]["ttl"] == dw._dw_prompt_cache_ttl()


def test_a_fact_that_changes_costs_only_its_own_tier():
    for minute in (1, 2):
        send(pl.compose(CORE, FACTS, tail(minute)))
    changed = FACTS + "\n- and tea (they said so)"
    content = send(pl.compose(CORE, changed, tail(3)))[0]["content"]
    assert marked(content) == [True, False, False]                           # the core is still read; the new facts seen once
    assert marked(send(pl.compose(CORE, changed, tail(4)))[0]["content"]) == [True, True, False]


def test_a_prompt_that_declares_nothing_is_still_learned_as_before():
    front = "You are JARVIS.\nYou can:\n- open apps\n"
    for minute in (1, 2, 3):
        out = send(front + f"\nIt is now 7:{minute}.")
    assert out[0]["content"][0]["text"] == front + "\n" and marked(out[0]["content"]) == [True, False]


def test_nothing_is_marked_when_caching_is_switched_off(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_PROMPT_CACHE_ENABLED", "false")
    for minute in (1, 2, 3):
        out = send(pl.compose(CORE, FACTS, tail(minute)))
    assert isinstance(out[0]["content"], str)


def test_how_much_of_a_request_is_ahead_of_its_last_cache_point():
    for minute in (1, 2):
        out = send(pl.compose(CORE, FACTS, tail(minute)))
    assert pl.marked_chars(out) == len(CORE) + 2 + len(FACTS)
    assert pl.marked_chars([{"role": "system", "content": "plain"}]) == 0
    assert pl.marked_chars([]) == 0 and pl.marked_chars(None) == 0
    assert pl.marked_chars([{"role": "system", "content": [{"type": "text", "text": "abc"}]}]) == 0


# -- what size of prefix a provider caches at all -----------------------------------------------

def test_a_size_that_is_marked_again_and_again_with_nothing_read_or_written_is_under_the_floor():
    floor = ce.CacheFloorLearner(ttl_s=3600)
    for n in range(3):
        assert not floor.below("m", 3000, now=100 + n)
        floor.observed("m", 3000, read=0, written=0, need=2, now=100 + n)
    assert floor.below("m", 3000, now=104) and floor.below("m", 1200, now=104)      # and anything smaller
    assert not floor.below("m", 3001, now=104)                                       # nothing is known of a larger one
    assert not floor.below("other-model", 3000, now=104)


def test_two_marked_calls_with_nothing_are_not_yet_proof():
    """A cached prefix needs two uses to pay for itself: the first writes it."""
    floor = ce.CacheFloorLearner(ttl_s=3600)
    floor.observed("m", 3000, read=0, written=0, need=2, now=1)
    floor.observed("m", 3000, read=0, written=0, need=2, now=2)
    assert not floor.below("m", 3000, now=3)


def test_one_read_proves_a_size_and_every_larger_one_cached():
    floor = ce.CacheFloorLearner(ttl_s=3600)
    for n in range(3):
        floor.observed("m", 3000, read=0, written=0, need=2, now=n)
    floor.observed("m", 2500, read=1200, written=0, need=2, now=5)
    assert not floor.below("m", 3000, now=6) and not floor.below("m", 2500, now=6)
    for n in range(3):
        floor.observed("m", 900, read=0, written=0, need=2, now=10 + n)
    assert floor.below("m", 900, now=14) and not floor.below("m", 2500, now=14)
    for n in range(4):                                                               # never under a size proven cached
        floor.observed("m", 2600, read=0, written=0, need=2, now=20 + n)
    assert not floor.below("m", 2600, now=30)


def test_a_smaller_size_found_under_the_floor_later_does_not_shrink_it():
    floor = ce.CacheFloorLearner(ttl_s=3600)
    for size in (3000, 900):
        for n in range(3):
            floor.observed("m", size, read=0, written=0, need=2, now=n)
    assert floor.below("m", 3000, now=5) and floor.below("m", 900, now=5)


def test_a_prompt_whose_front_is_learned_is_held_to_the_same_floor():
    """A prompt that declares nothing (its front is learned by comparison)
    is not marked either once a prefix its size is known not to be cached."""
    front = "You are a helper for a test.\nYou can:\n- do one thing\n"
    nothing = {"prompt_tokens": 90, "prompt_tokens_details": {"cached_tokens": 0}, "cache_creation_input_tokens": 0}
    for minute in range(1, 7):
        out = send(front + f"\nIt is now 7:{minute}.")
        dw.dw_cache_outcome("m", pl.marked_chars(out), nothing)
    assert isinstance(send(front + "\nIt is now 7:9.")[0]["content"], str)
    for minute in (1, 2, 3):                                                 # another model learns its own
        other = send(front + f"\nIt is now 7:{minute}.", model="another")
    assert marked(other[0]["content"]) == [True, False]


def test_a_write_or_a_read_between_them_starts_the_count_again():
    floor = ce.CacheFloorLearner(ttl_s=3600)
    for read, written in ((0, 0), (0, 0), (0, 700), (0, 0), (0, 0)):
        floor.observed("m", 3000, read=read, written=written, need=2, now=1)
    assert not floor.below("m", 3000, now=2)


def test_what_was_learned_is_asked_again_after_the_window():
    floor = ce.CacheFloorLearner(ttl_s=60)
    for n in range(3):
        floor.observed("m", 3000, read=0, written=0, need=2, now=n)
    assert floor.below("m", 3000, now=30) and not floor.below("m", 3000, now=100)


def test_an_unmarked_request_teaches_nothing():
    floor = ce.CacheFloorLearner(ttl_s=60)
    for n in range(5):
        floor.observed("m", 0, read=0, written=0, need=2, now=n)
    assert not floor.below("m", 0, now=6) and not floor.below("m", 10, now=6)


def test_a_tier_under_the_providers_floor_is_no_longer_marked_and_a_larger_one_still_is():
    usage = {"prompt_tokens": 400, "prompt_tokens_details": {"cached_tokens": 0}, "cache_creation_input_tokens": 0}
    for minute in range(1, 6):
        out = send(pl.compose(CORE, FACTS, tail(minute)))
        dw.dw_cache_outcome("m", pl.marked_chars(out), usage)
    assert isinstance(send(pl.compose(CORE, FACTS, tail(7)))[0]["content"], str)     # plain: nothing would be cached
    big = CORE + "\n- " + "x" * 4000
    for minute in (1, 2):
        out = send(pl.compose(big, FACTS, tail(minute)))
    assert marked(out[0]["content"]) == [True, True, False]
    assert marked(send(pl.compose(CORE, FACTS, tail(8)), model="another")[0]["content"]) == [True, True, False]


def test_the_tools_count_toward_the_size_of_a_prefix():
    usage = {"prompt_tokens": 400, "prompt_tokens_details": {"cached_tokens": 0}, "cache_creation_input_tokens": 0}
    for minute in range(1, 6):
        out = send(pl.compose(CORE, "", tail(minute)))
        dw.dw_cache_outcome("m", pl.marked_chars(out), usage)
    assert isinstance(send(pl.compose(CORE, "", tail(7)))[0]["content"], str)
    tools = [{"function": {"name": "big", "description": "d" * 2000}}]
    assert marked(send(pl.compose(CORE, "", tail(8)), tools=tools)[0]["content"]) == [True, False]


def test_a_read_reported_by_the_provider_keeps_the_tier_marked():
    usage = {"prompt_tokens": 1618, "prompt_tokens_details": {"cached_tokens": 1543}}
    for minute in range(1, 8):
        out = send(pl.compose(CORE, FACTS, tail(minute)))
        dw.dw_cache_outcome("m", pl.marked_chars(out), usage)
    assert marked(out[0]["content"]) == [True, True, False]


def test_a_write_reported_by_the_provider_is_not_counted_as_nothing():
    """The first marked call WRITES the prefix and reads nothing: that is the
    cache working, not a prefix under the floor."""
    nothing = {"prompt_tokens": 400, "prompt_tokens_details": {"cached_tokens": 0}, "cache_creation_input_tokens": 0}
    wrote = dict(nothing, cache_creation_input_tokens=380)
    for usage in (nothing, nothing, wrote, nothing, nothing):
        dw.dw_cache_outcome("m", 3000, usage)
    assert not ce.get_cache_floor_learner().below("m", 3000)
    dw.dw_cache_outcome("m", 3000, nothing)
    assert ce.get_cache_floor_learner().below("m", 3000)


def test_what_a_request_came_back_with_never_breaks_a_call():
    for usage in (None, {}, "x", {"prompt_tokens_details": "x"}, {"cache_creation_input_tokens": "many"}):
        dw.dw_cache_outcome("m", 3000, usage)
    dw.dw_cache_outcome("m", 0, {"prompt_tokens": 1})
    assert not ce.get_cache_floor_learner().below("m", 3000)


# -- whose cache, and for how long --------------------------------------------------------------

def test_reuse_is_counted_for_the_cache_it_would_be_written_to_within_the_time_that_cache_keeps_it():
    """A hedge's second request goes to another provider on the slowest tenth
    of turns. Counted with the first provider's sightings, every one of them
    was marked -- a cache write (a quarter more than plain input) that was
    never read back, because the next one came long after that cache had
    let it go."""
    tracker = ce.PromptSignatureTracker(ttl_s=3600)

    def seen(at, scope="", ttl_s=None):
        ok, why = ce.should_cache_write(CORE, write_mult=1.25, read_mult=0.1, tracker=tracker, now=at, scope=scope,
                                        ttl_s=ttl_s)
        return ok, why["uses_in_window"]
    assert seen(0) == (False, 1) and seen(10) == (True, 2) and seen(20) == (True, 3)      # the first provider's own
    assert seen(30, "claude|haiku", 300) == (False, 1)        # another cache: its own count, from one
    assert seen(900, "claude|haiku", 300) == (False, 1)       # the earlier sighting is older than that cache keeps
    assert seen(1000, "claude|haiku", 300) == (True, 2)       # a burst: now it is read back
    assert seen(1100, "claude|haiku", 300) == (True, 3)
    assert seen(1100, "claude|another-model", 300) == (False, 1)
    assert seen(1200) == (True, 4)                            # and the first provider's count was never theirs
    assert seen(5000, "claude|haiku", 0) == (False, 1)        # a lifetime nobody could say: never written


def test_sightings_are_counted_within_a_shorter_time_without_losing_the_window():
    tracker = ce.PromptSignatureTracker(ttl_s=3600)
    for at in (0, 100, 200, 1000):
        tracker.observe("sig", now=at)
    assert tracker.frequency("sig", now=1000) == 4 and tracker.frequency("sig", now=1000, within=300) == 1
    assert tracker.frequency("sig", now=1000, within=850) == 2 and tracker.frequency("sig", now=1000, within=5000) == 4
    assert tracker.observe("sig", now=1001, within=300) == 2 and tracker.observe("other", now=1001, within=300) == 1


def test_a_request_to_another_provider_is_marked_only_once_that_provider_would_read_it_back(monkeypatch):
    clock = {"at": 1000.0}
    monkeypatch.setattr(ce.time, "time", lambda: clock["at"])
    for _ in range(3):                                       # the lane's own provider has seen this prefix often
        send(pl.compose(CORE, FACTS, tail(1)))

    def to_claude():
        out = dw.dw_cache_stable_system([{"role": "system", "content": pl.compose(CORE, FACTS, tail(2))},
                                         {"role": "user", "content": "x"}], kind="haiku|turn", model="haiku",
                                        provider="claude", cache_ttl_s=300)
        return out[0]["content"]
    assert isinstance(to_claude(), str)                      # an isolated second request: not marked
    clock["at"] += 900
    assert isinstance(to_claude(), str)                      # another, a quarter of an hour on: still not
    clock["at"] += 30
    assert marked(to_claude()) == [True, True, False]        # a burst (the first provider is failing): marked
    clock["at"] += 30
    assert marked(to_claude()) == [True, True, False]
    assert marked(send(pl.compose(CORE, FACTS, tail(3)))[0]["content"]) == [True, True, False]   # the lane's own: as ever


def test_each_model_of_another_provider_has_its_own_cache_and_its_own_count():
    def to(model):
        return dw.dw_cache_stable_system([{"role": "system", "content": pl.compose(CORE, FACTS, tail(2))},
                                          {"role": "user", "content": "x"}], kind=f"{model}|turn", model=model,
                                         provider="claude", cache_ttl_s=300)[0]["content"]
    assert isinstance(to("one-model"), str) and marked(to("one-model")) == [True, True, False]
    assert isinstance(to("another-model"), str)               # the first model's sightings are not this one's


# -- the real prompts ---------------------------------------------------------------------------

_DIGESTS = """
import sys, json, asyncio
sys.path.insert(0, %r)
from backend.core import prompt_layout as pl, app_hands as h, voice_two_brain as tb, voice_deep_brain as vdb
tools = pl.stable_first([tb.delegate_tool("- do things")], [tb.resume_tool(), tb.amend_tool("a task")])
print(json.dumps({
  "hands": pl.digests(pl.compose(h._SYSTEM), pl.canonical([h.step_tool()])),
  "fast": pl.digests(pl.compose(tb.fast_system("- do things"), "facts", "It is now."), tools),
  "planner": pl.digests(pl.compose(vdb._PLANNER_SYSTEM + "- a capability", tail="It is now."), None)}, sort_keys=True))
"""


def test_the_real_prompts_stable_tiers_are_the_same_bytes_in_another_process():
    """A set or dict whose order follows the process's hash seed, anywhere in
    a prompt's stable tiers or its tools, would make every boot a cache miss."""
    def run(seed: str) -> str:
        done = subprocess.run([sys.executable, "-c", _DIGESTS % str(REPO)], capture_output=True, text=True, timeout=180,
                              env={**__import__("os").environ, "PYTHONHASHSEED": seed})
        assert done.returncode == 0, done.stderr[-800:]
        return done.stdout.strip().splitlines()[-1]
    one, two = run("1"), run("4242")
    assert one == two and set(json.loads(one)) == {"hands", "fast", "planner"}
    assert all(len(d["core"]) == 64 for d in json.loads(one).values())


def test_the_hands_and_the_planner_state_their_tiers_and_keep_the_clock_out_of_the_core():
    from backend.core import app_hands as h

    assert pl.declared(pl.compose(h._SYSTEM)) == (len(h._SYSTEM),)
    hands = (REPO / "backend/core/app_hands.py").read_text(encoding="utf-8")
    assert '{"role": "system", "content": prompt_layout.compose(_SYSTEM)}' in hands
    planner = (REPO / "backend/core/voice_deep_brain.py").read_text(encoding="utf-8")
    assert 'prompt_layout.compose(f"{_PLANNER_SYSTEM}{catalogue}",' in planner
    assert 'tail=f"It is now {now_display()}.")' in planner


def test_no_voice_prompt_puts_the_clock_into_a_system_text_by_hand():
    """The clock belongs to the tail (``compose(..., tail=)``). A system text
    built with an f-string around ``now_display()`` put it wherever the
    f-string did -- between the core and the notes, where a second tier could
    never be cached."""
    for name in ("voice_two_brain.py", "voice_deep_brain.py", "app_hands.py"):
        tree = ast.parse((REPO / "backend/core" / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Dict) and any(isinstance(k, ast.Constant) and k.value == "role" for k in node.keys)):
                continue
            pairs = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
            role = pairs.get("role")
            if not (isinstance(role, ast.Constant) and role.value == "system"):
                continue
            content = pairs.get("content")
            assert not isinstance(content, ast.JoinedStr), f"{name}:{node.lineno}: a system text built by f-string"
