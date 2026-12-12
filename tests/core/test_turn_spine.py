"""A spoken turn on the event spine: one identifier every sense names it by, its structure said as it happens.

Cockpit spec section 18.1, steps 1-2:

* each turn ``turn_trace`` opens takes a ``v-N`` from the spine's shared
  counter -- a pop, never a file -- and the ambient ``current_ref()`` names
  it (None outside a turn, never raising);
* ``turn.opened`` / ``.milestone`` / ``.look`` / ``.act`` / ``.settled``
  carry the turn's shape and NEVER its words, audio, a stage's attributes or
  what was heard of a reply; the settled event fits the spine by dropping
  its shortest stages first, and says how many;
* the hands' and Sight's ledgers stamp the turn; hearing outcomes name it by
  the words' id (an implicit correction is judged during the NEXT turn);
* the slow-against-its-own-median rule lives once (``sense_baseline``).
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import random
import statistics
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import event_spine as es, policy_file
from backend.core import hands_ledger as hl
from backend.core import turn_spine as ts
from backend.core import turn_trace as tt
from backend.core.ouroboros.governance import sense_baseline as sb

REPO = Path(__file__).resolve().parents[2]
# The policy's own section first, so a key the spine comes to require is present here too;
# only the sizes and timings these tests need are their own.
POLICY = {
    **policy_file.section("event_spine"),
    "max_events": 500, "max_age_s": 3600, "segment_events": 100, "queue_max": 256, "batch_max": 32,
    "lock_timeout_s": 0.3, "say_max_chars": 120, "event_max_bytes": 4096, "id_block": 4,
    "poll_min_s": 0.01, "poll_max_s": 0.05, "read_max": 500, "op_refs_max": 3, "turn_refs_max": 3,
    "reserve": {"kernel": ["finding", "turn"], "ov": ["finding", "op"]},
}
SECRET = "the vault code is swordfish"


def settings(**changes):
    s = es.parse({**POLICY, **changes})
    assert s is not None
    return s


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_TURN_TRACE", "JARVIS_TURN_WATCHDOG"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.3")
    es.reset_for_tests()
    tt.reset_for_tests()
    yield tmp_path
    tt.reset_for_tests()
    es.reset_for_tests()


def attached(monkeypatch, folder: Path, **changes) -> es.Spine:
    s = settings(**changes)
    monkeypatch.setattr(es, "settings", lambda: s)
    monkeypatch.setattr(es, "directory", lambda: folder)
    spine = es.attach("kernel")
    assert spine is not None
    return spine


def events(spine: es.Spine) -> List[Dict[str, Any]]:
    assert spine.flush(5)
    return list(es.read().events)


def kept(path: Path, count: int = 1, limit: float = 5.0) -> List[Dict[str, Any]]:
    end = time.monotonic() + limit
    while True:
        rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        if len(rows) >= count or time.monotonic() > end:
            return rows
        time.sleep(0.02)


async def settled_turns(path: Path, count: int = 1) -> List[Dict[str, Any]]:
    return await asyncio.to_thread(kept, path, count)


# -- the identifier ---------------------------------------------------------------------------------------

def test_a_turn_identifier_is_a_pop_and_never_a_file(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    reserved_by: List[str] = []
    real = spine.ids.reserve

    def watched(family):
        reserved_by.append(threading.current_thread().name)
        return real(family)
    monkeypatch.setattr(spine.ids, "reserve", watched)
    assert [es.new_id_now("turn") for _ in range(4)] == ["v-1", "v-2", "v-3", "v-4"]
    assert es.new_id_now("turn") is None                       # the block is empty: None, not a wait
    assert spine.ids.inline == 0 and threading.current_thread().name not in reserved_by


@pytest.mark.parametrize("family", ["backlog", "", None, 7])
def test_a_family_without_identifiers_is_none_never_an_error(monkeypatch, _clean, family):
    attached(monkeypatch, _clean / "spine")
    assert es.new_id_now(family) is None


def test_without_a_spine_there_is_no_identifier_and_no_event():
    assert es.spine() is None and es.new_id_now("turn") is None and ts.allocate() is None
    assert ts.publish("v-1", ts.OPENED, "x") is False and es.fits(ts.SETTLED, "x", data={"a": 1}) is True


def test_the_writer_refills_the_turn_block_so_a_turn_never_waits(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    assert es.new_id_now("turn") == "v-1" and es.new_id_now("turn") == "v-2"
    assert es.publish("turn.opened", "a spoken turn began", id="v-1") and spine.flush(5)
    deadline = time.monotonic() + 5
    while len(spine.ids._have.get("turn", [])) < 6 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert [es.new_id_now("turn") for _ in range(6)] == [f"v-{n}" for n in range(3, 9)]


@pytest.mark.parametrize("ref,answer", [("v-1", True), ("v-0", False), ("v-01", False), ("t-1", False),
                                         ("o-1", False), ("v-1 ", False), (None, False), (3, False)])
def test_what_is_written_as_a_turns_identifier(ref, answer):
    assert ts.is_ref(ref) is answer and (ts.stamp(ref) == ref if answer else ts.stamp(ref) is None)


def _cockpit_prefixes() -> Dict[str, str]:
    """Every ``x-`` the cockpit already names something by: a ``REF_PREFIX``
    constant, or an f-string that builds ``x-{n}`` (both read from the source)."""
    found: Dict[str, str] = {}
    listed = subprocess.run(["git", "grep", "-l", "-E", r"REF_PREFIX|f[\"'][A-Za-z]-\{", "--", "backend/*.py"],
                            cwd=REPO, capture_output=True, text=True, check=False).stdout.split()
    assert listed, "git grep found no file: the scan would prove nothing"
    for path in (REPO / name for name in listed):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(
                node, ast.AnnAssign) else []
            value = getattr(node, "value", None)
            if (any(getattr(t, "id", "") == "REF_PREFIX" for t in targets)
                    and isinstance(value, ast.Constant) and isinstance(value.value, str)):
                found[value.value.rstrip("-")] = str(path.relative_to(REPO))
            if (isinstance(node, ast.JoinedStr) and len(node.values) == 2
                    and isinstance(node.values[0], ast.Constant) and isinstance(node.values[1], ast.FormattedValue)):
                head = str(node.values[0].value)
                if len(head) == 2 and head[1] == "-" and head[0].isalpha():
                    found.setdefault(head[0], str(path.relative_to(REPO)))
    return found


def test_no_spine_identifier_shares_a_prefix_with_another_cockpit_reference():
    """``/expand t-3`` is a tool body and ``/cancel t-3`` a background command:
    a spine family on any prefix the cockpit already uses would give one name
    to two things. The spine's own families are the ones it allows."""
    cockpit = _cockpit_prefixes()
    clashes = {p: where for p, where in cockpit.items() if p in set(es.ID_PREFIX.values())}
    # Known before turns were named: the op block buffer's o-N (an operation's
    # collapsed block) beside the spine's o-N (the operation). Nothing more.
    assert set(clashes) <= {"o"}, clashes
    assert es.ID_PREFIX["turn"] == "v" and cockpit.get("t", "").endswith(("tool_render_store.py", "command_plane.py"))


# -- the turn on the stream ------------------------------------------------------------------------------

async def test_a_turn_is_named_and_its_shape_said_and_never_its_words(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    assert tt.current_ref() is None
    async with tt.turn("cmd-1", text=SECRET, utterance="utt-1"):
        inside = tt.current_ref()
        async with tt.span("brain.fast", model="secret-model"):
            await asyncio.sleep(0.01)
        tt.milestone("first_sound")
        tt.looked(caller="voice", profile="strict", reason="allowed", role="read", ms=12.0, ok=True)
        tt.acted(action="open_app", ok=True, continues=True)
        tt.interruption(kind="barge_in", heard="the vault code", unsaid="is swordfish")
    (record,) = await settled_turns(_clean / "turn-traces.jsonl")
    assert inside == "v-1" and tt.current_ref() is None and record["ref"] == "v-1"
    said = [e for e in events(spine) if e.get("id") == "v-1"]
    assert [e["kind"] for e in said] == ["turn.opened", "turn.milestone", "turn.look", "turn.act", "turn.settled"]
    flat = json.dumps(said)
    assert "swordfish" not in flat and "vault" not in flat and "secret-model" not in flat and "opened_in" not in flat
    opened, _, look, act, done = said
    assert opened["data"] == {"turn_id": "cmd-1", "utterance": "utt-1", "session": opened["data"]["session"]}
    assert look["data"]["reason"] == "allowed" and act["data"]["action"] == "open_app"
    assert [s["name"] for s in done["data"]["stages"]] == ["brain.fast"] and "stages_dropped" not in done["data"]
    assert done["data"]["interrupted"]["kind"] == "barge_in" and set(done["data"]["interrupted"]) == {"kind", "at_ms"}
    assert tt.ref_of(turn_id="cmd-1") == "v-1" and tt.ref_of(utterance="utt-1") == "v-1"   # after it ended


async def test_a_turn_with_no_identifier_runs_and_is_not_said(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    while es.new_id_now("turn"):
        pass                                                    # the block is empty
    async with tt.turn("cmd-2", text="hello"):
        assert tt.current_ref() is None
        tt.milestone("first_sound")
    (record,) = await settled_turns(_clean / "turn-traces.jsonl")
    assert "ref" not in record and record["outcome"] == "answered"
    assert not [e for e in events(spine) if str(e.get("kind", "")).startswith("turn.")]


async def test_a_spine_that_raises_costs_the_turn_nothing(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine")

    def broken(*_a, **_k):
        raise RuntimeError("the spine is broken")
    monkeypatch.setattr(es, "publish", broken)
    monkeypatch.setattr(es, "fits", broken)
    async with tt.turn("cmd-3", text="hello"):
        tt.milestone("first_sound")
        tt.acted(action="open_app", ok=False)
    (record,) = await settled_turns(_clean / "turn-traces.jsonl")
    assert record["outcome"] == "answered" and record["ref"] == "v-1" and record["acts"][0]["ok"] is False


async def test_a_continued_turn_names_the_one_it_goes_on_from(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    async with tt.turn("cmd-a", text="play some music"):
        pass
    async with tt.turn("cmd-b", text="no, jazz"):
        tt.continues("cmd-a", how="redirected")
    await settled_turns(_clean / "turn-traces.jsonl", 2)
    done = [e for e in events(spine) if e["kind"] == "turn.settled"]
    assert [e["id"] for e in done] == ["v-1", "v-2"] and done[1]["data"]["continues"] == "v-1"


def test_the_remembered_turns_are_bounded_oldest_first(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine")                    # turn_refs_max: 3
    for n in range(1, 4):
        ts.remember(f"v-{n}", turn_id=f"cmd-{n}", utterance=f"utt-{n}")
    assert ts.recall(turn_id="cmd-1") is None                  # 6 keys past a bound of 3: the oldest went
    assert ts.recall(turn_id="cmd-2") is None and ts.recall(utterance="utt-2") == "v-2"   # exactly 3 kept
    assert ts.recall(utterance="utt-3") == "v-3" and ts.recall(turn_id="cmd-3") == "v-3"
    assert ts.recall() is None and ts.recall(turn_id="never") is None
    ts.remember(None, turn_id="cmd-9")
    assert ts.recall(turn_id="cmd-9") is None


def test_a_turn_remembered_again_is_the_newest(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine")                    # turn_refs_max: 3
    for n in (1, 2, 3):
        ts.remember(f"v-{n}", turn_id=f"cmd-{n}")
    ts.remember("v-1", turn_id="cmd-1")                         # named again (a continued turn)
    ts.remember("v-4", turn_id="cmd-4")
    assert ts.recall(turn_id="cmd-1") == "v-1" and ts.recall(turn_id="cmd-2") is None


def test_an_event_with_no_turn_identifier_is_never_published(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine")
    assert ts.publish(None, ts.OPENED, "a spoken turn began", {"turn_id": "cmd-1"}) is False
    assert ts.publish("", ts.MILESTONE, "first sound") is False
    assert not [e for e in events(spine) if str(e.get("kind", "")).startswith("turn.")]


def test_an_event_exactly_the_size_limit_is_written_whole():
    event = {"kind": "turn.opened", "say": "x"}
    size = len(json.dumps(event, sort_keys=True, separators=(",", ":")))
    assert es._fits(event, size) and not es._fits(event, size - 1)


# -- the settled event fits ------------------------------------------------------------------------------

def _record(durations: List[float]) -> Dict[str, Any]:
    spans = [{"name": f"stage.{i}", "start_ms": float(i), "ms": ms, "status": "ok", "id": f"s{i}", "parent": "",
              "opened_in": "backend/x.py in f", "attrs": {"words": SECRET}} for i, ms in enumerate(durations)]
    return {"schema": "turn_trace.1", "turn_id": "cmd-1", "session": "ab", "outcome": "answered",
            "milestones": {"done": 900.0}, "spans": spans, "text": SECRET}


def test_a_settled_turn_too_large_drops_its_shortest_stages_first_and_says_how_many(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine", event_max_bytes=1500)
    durations = [float(d) for d in random.Random(7).sample(range(1, 4000), 40)]
    data = ts.settled_data(_record(durations))
    fitted = ts.fitted("v-1", "turn answered in 0.9s", data)
    dropped = fitted["stages_dropped"]
    kept_ms = sorted(s["ms"] for s in fitted["stages"])
    assert 0 < dropped < 40 and len(fitted["stages"]) == 40 - dropped
    assert kept_ms == sorted(durations)[dropped:]               # the slowest are what a sense reads
    assert es.fits(ts.SETTLED, "turn answered in 0.9s", id="v-1", data=fitted)
    assert not es.fits(ts.SETTLED, "turn answered in 0.9s", id="v-1", data=ts._trimmed(data, dropped - 1))
    assert SECRET not in json.dumps(fitted) and "opened_in" not in json.dumps(fitted)


def test_a_settled_turn_that_fits_is_left_whole(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine")
    data = ts.settled_data(_record([5.0, 1.0]))
    assert ts.fitted("v-1", "turn answered", data) == data


def test_when_even_no_stages_fit_the_spine_says_the_data_was_left_out(monkeypatch, _clean):
    spine = attached(monkeypatch, _clean / "spine", event_max_bytes=512)
    record = {**_record([1.0, 2.0]), "acts": [{"at_ms": 1.0, "action": "a" * 600, "ok": True, "continues": False}]}
    assert ts.settled("v-1", record) is True
    (event,) = [e for e in events(spine) if e["kind"] == "turn.settled"]
    assert "data" not in event                                  # the spine's own rule: left out, and said


# -- the senses' ledgers name the turn -------------------------------------------------------------------

async def test_the_hands_ledger_stamps_the_turn_even_across_a_thread_pool(monkeypatch, _clean):
    attached(monkeypatch, _clean / "spine")
    step = {"action": hl.actions()[0], "outcome": "done"}
    seen: List[Dict[str, Any]] = []
    monkeypatch.setattr(hl, "keep_now", lambda **s: seen.append(hl.entry_of(**s)) or True)
    async with tt.turn("cmd-h", text="press it"):
        inside = hl.entry_of(**step)
        await hl.keep_soon(**step)                             # run_in_executor: the worker has no context
    assert hl.entry_of(**step)["turn"] is None and inside["turn"] == "v-1" and seen[0]["turn"] == "v-1"
    assert hl.entry_of(**step, turn="o-1")["turn"] is None and hl.entry_of(**step, turn=SECRET)["turn"] is None
    assert set(inside) == set(hl.fields()) and hl.structural(inside)


@pytest.mark.parametrize("turn,ok", [(None, True), ("v-7", True), ("o-7", False), (SECRET, False), (7, False)])
def test_a_hands_record_reads_with_a_turn_without_one_and_never_with_words(turn, ok):
    old = {k: v for k, v in hl.entry_of(action=hl.actions()[0], outcome="done", at=1.0).items() if k != "turn"}
    assert hl.structural(old)                                   # kept before turns were named: still read
    assert hl.structural({**old, "turn": turn}) is ok
    assert not hl.structural({**old, "turn": "v-1", "words": "x"})


def _observation(**changes) -> Any:
    verdict = SimpleNamespace(allowed=True, reason=SimpleNamespace(value="allowed"), caller="voice", profile="strict")
    base = dict(at=1.0, trust_level="untrusted_screen_observation", display_id=1, stream_generation=1, content_seq=1,
                window_id=None, bundle_id=None, verdict=verdict, text_redacted=False, text="",
                retained_frame_path=None, retained_text_path=None, tier2_eligible=False)
    return SimpleNamespace(**{**base, **changes})


async def test_sights_ledger_stamps_the_turn_it_looked_for(monkeypatch, _clean):
    from backend.vision import observation_ledger as ol
    attached(monkeypatch, _clean / "spine")
    taken: List[Any] = []
    monkeypatch.setattr(ol, "keep_now", lambda observation, turn=ts.AMBIENT: taken.append(turn) or True)
    async with tt.turn("cmd-s", text="what is on my screen"):
        inside = ol.entry_of(_observation(), root=_clean)
        assert await ol.keep(_observation())
    assert inside["turn"] == "v-1" and taken == ["v-1"]
    assert ol.entry_of(_observation(), root=_clean)["turn"] is None       # JARVIS's own watching: no turn
    assert await ol.keep(_observation()) and taken[-1] is None


async def test_a_hearing_outcome_names_the_turn_of_its_words_not_the_one_running(monkeypatch, _clean):
    from backend.voice import hearing_outcomes as ho
    attached(monkeypatch, _clean / "spine")
    async with tt.turn("cmd-1", text="call mom", utterance="utt-1"):
        pass
    async with tt.turn("cmd-2", text="no, call tom", utterance="utt-2"):
        assert tt.current_ref() == "v-2"
        assert ho._turn_ref("utt-1") == "v-1"                    # the correction is about the turn before
    assert ho._turn_ref("never-heard") is None and ho._turn_ref("") is None


# -- the learned baseline ---------------------------------------------------------------------------------

def _reference_slow(value: float, values: List[float], factor: float, excess_s: float, min_samples: int):
    """The rule as both senses wrote it before it lived in one place."""
    if len(values) < min_samples:
        return None
    median = statistics.median(values)
    if value > median * factor and (value - median) / 1000.0 >= excess_s:
        return (value - median) / 1000.0
    return None


def test_the_baseline_judges_exactly_as_the_senses_did():
    rng = random.Random(18)
    for _ in range(400):
        values = [rng.choice([rng.uniform(1, 5000), float(rng.randint(1, 50) * 100)]) for _ in range(rng.randint(1, 12))]
        rule = sb.Rule(rng.choice([1.5, 2.0, 3.0]), rng.choice([0.0, 0.5, 1.0]), rng.randint(2, 6))
        usual = sb.learn([("k", v) for v in values], rule.min_samples).get("k")
        value = rng.choice(values + [rng.uniform(0, 20000)])
        assert sb.excess_s(value, usual, rule) == _reference_slow(value, values, rule.slow_factor,
                                                                    rule.slow_excess_s, rule.min_samples)


def test_slow_is_strictly_above_the_factor_and_at_least_the_excess():
    usual = sb.learn([("k", 1000.0)] * 4, 2)["k"]
    rule = sb.Rule(3.0, 1.0, 2)
    assert sb.excess_s(3000.0, usual, rule) is None              # exactly the factor: not slow
    assert sb.excess_s(3000.5, usual, rule) == pytest.approx(2.0005)
    assert sb.excess_s(2000.0, usual, sb.Rule(1.5, 1.0, 2)) == 1.0   # exactly the excess: slow
    assert sb.excess_s(1999.9, usual, sb.Rule(1.5, 1.0, 2)) is None
    assert sb.excess_s(1e9, None, rule) is None                  # no usual: nothing is judged


def test_a_key_seen_too_few_times_has_no_baseline_and_junk_is_no_reading():
    learned = sb.learn([("a", 1), ("a", 2), ("b", 5), ("c", True), ("c", "x"), ("c", float("nan")),
                        ("c", float("inf")), ("c", None)], 2)
    assert sb.medians(learned) == {"a": 1.5} and learned["a"].n == 2 and learned["a"].mad == 0.5


@pytest.mark.parametrize("junk", [True, False, float("nan"), float("inf"), float("-inf"), "x", None])
def test_each_kind_of_junk_is_no_reading_however_often_it_is_seen(junk):
    assert sb.learn([("k", junk)] * 5, 2) == {}


def test_the_robust_spread_and_how_far_a_reading_lies():
    assert sb.MAD_TO_SIGMA == pytest.approx(1.4826, abs=1e-4)
    usual = sb.learn([("k", v) for v in (90, 100, 100, 110, 1000)], 2)["k"]   # one outlier moves nothing
    assert usual.median == 100 and usual.mad == 10
    assert sb.deviation(130, usual) == pytest.approx(30 / (10 * sb.MAD_TO_SIGMA))
    assert sb.deviation(70, usual) < 0
    assert sb.deviation(130, sb.learn([("k", 5)] * 3, 2)["k"]) is None          # a history that does not vary
    assert sb.deviation(130, None) is None


def test_the_rule_is_the_senses_own_policy():
    found = {"slow_factor": 3, "slow_excess_s": 1, "baseline_min_samples": 8}
    assert sb.Rule.of(found) == sb.Rule(3.0, 1.0, 8)


def test_no_sense_keeps_its_own_copy_of_the_median_rule():
    sensors = REPO / "backend/core/ouroboros/governance/intake/sensors"
    for path in sorted(sensors.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        assert "statistics.median" not in source and "median *" not in source, path
