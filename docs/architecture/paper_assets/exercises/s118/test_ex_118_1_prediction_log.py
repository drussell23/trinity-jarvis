"""Tests for Exercise 118.1. Run: pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_1"""
from __future__ import annotations

import copy
import hashlib
import json
import random

import pytest

from _exlib import load

m = load("ex_118_1_prediction_log")

S = m.Step
RUN = S("run_tests", "Terminal", "repo")
OPEN = S("open", "Finder", "report.pdf")
SUM = S("summarise", "Notes", "failures")


def sha(prev, body):
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(prev.encode("ascii") + raw).hexdigest()


def small_log():
    log = m.PredictionLog()
    log.commit(1.0, {"pairs": [(RUN, 0.5), (OPEN, 0.3)], "freq": [(SUM, 0.9)]})
    log.reveal(2.0, RUN)
    log.commit(3.0, {"pairs": [(OPEN, 0.6)], "freq": []})
    log.reveal(4.0, S("say", "JARVIS", "hello"), kind="chit_chat")
    log.commit(5.0, {"pairs": [(SUM, 0.2), (OPEN, 0.2), (RUN, 0.2), (S("x", "y", "z"), 0.2)]})
    log.reveal(6.0, S("x", "y", "z"), cls="B")
    return log


def test_link_digest_and_head_follow_the_spec():
    body = {"type": "commit", "ts": 1.0, "guesses": {}}
    assert m.link_digest(m.GENESIS, body) == sha(m.GENESIS, body)
    assert m.head_of([]) == m.GENESIS
    log = m.PredictionLog()
    assert log.head == m.GENESIS
    d1 = log.commit(1.0, {"p": [(RUN, 0.4)]})
    assert log.entries[0]["prev"] == m.GENESIS and log.entries[0]["digest"] == d1 == log.head
    assert log.entries[0]["body"]["guesses"] == {"p": [["run_tests", "Terminal", "repo", 0.4]]}
    d2 = log.reveal(2.0, RUN)
    assert log.entries[1]["prev"] == d1 and log.head == d2
    assert log.entries[1]["body"] == {"type": "reveal", "ts": 2.0, "step": RUN.key(),
                                      "kind": "actionable", "cls": "A"}
    assert m.verify(log.entries) is None


def test_commit_comes_before_reveal_and_time_moves_forward():
    log = m.PredictionLog()
    with pytest.raises(ValueError):
        log.reveal(1.0, RUN)                     # nothing committed
    log.commit(5.0, {"p": [(RUN, 0.5)]})
    with pytest.raises(ValueError):
        log.commit(6.0, {"p": []})               # a round is open
    with pytest.raises(ValueError):
        log.reveal(5.0, RUN)                     # not later than the commit
    with pytest.raises(ValueError):
        log.reveal(6.0, RUN, kind="banter")
    with pytest.raises(ValueError):
        log.reveal(6.0, RUN, cls="G")
    assert len(log.entries) == 1                 # refusals append nothing
    log.reveal(6.0, RUN)
    with pytest.raises(ValueError):
        log.commit(6.0, {"p": []})               # equal time is not later
    assert len(log.entries) == 2 and m.verify(log.entries) is None


@pytest.mark.parametrize("guesses", [
    [(S(str(i), "a", "o"), 0.1) for i in range(6)],          # six guesses
    [(RUN, 0.6), (OPEN, 0.5)],                               # sum above 1
    [(RUN, -0.1)], [(RUN, 1.5)], [(RUN, float("nan"))],      # not a probability
    [(RUN, 0.2), (RUN, 0.3)],                                # the same step twice
])
def test_bad_guesses_are_refused(guesses):
    log = m.PredictionLog()
    with pytest.raises(ValueError):
        log.commit(1.0, {"p": guesses})
    assert log.entries == [] and log.head == m.GENESIS
    log.commit(1.0, {"p": [(RUN, 0.5), (OPEN, 0.5)]})        # exactly 1 is fine


def test_tampering_is_found_at_the_entry_changed():
    log = small_log()
    good = copy.deepcopy(log.entries)
    bad = copy.deepcopy(good)
    bad[2]["body"]["guesses"]["pairs"][0][3] = 0.99          # improved with hindsight
    assert m.verify(bad) == 2
    bad[2]["digest"] = sha(bad[2]["prev"], bad[2]["body"])   # re-hashed: the next link breaks
    assert m.verify(bad) == 3
    assert m.verify(good[:2] + good[3:]) == 2                # a deleted entry
    assert m.verify([good[1], good[0]] + good[2:]) == 0      # swapped
    assert m.verify(good[:3] + [{"prev": good[2]["digest"]}]) == 3   # malformed, no exception
    assert m.verify(good[:5]) is None                        # an open last round is fine
    with pytest.raises(ValueError):
        m.score(bad, "pairs")


def test_a_consistent_rewrite_is_caught_only_by_time_or_by_the_head():
    log = small_log()
    rewritten, prev = [], m.GENESIS
    for e in copy.deepcopy(log.entries):
        if e["body"]["type"] == "commit" and e["body"]["ts"] == 5.0:
            e["body"]["guesses"]["pairs"] = [["x", "y", "z", 0.9]]
        e["prev"], e["digest"] = prev, sha(prev, e["body"])
        prev = e["digest"]
        rewritten.append(e)
    assert m.verify(rewritten) is None               # the chain alone cannot see this
    assert m.head_of(rewritten) != log.head          # a head kept elsewhere can
    back, prev = copy.deepcopy(log.entries), m.GENESIS
    back[4]["body"]["ts"] = 3.5                      # moved back past the reveal at 4.0
    for e in back:
        e["prev"], e["digest"] = prev, sha(prev, e["body"])
        prev = e["digest"]
    assert m.verify(back) == 4


def test_score_is_strict_top3_with_exclusions():
    log = small_log()
    # Round 1 hit; round 2 chit-chat, not scored; round 3: four guesses tie at 0.2 and the fourth
    # stored is the true one, so it is outside the top three.
    assert m.score(log.entries, "pairs") == (1, 2)
    assert m.score(log.entries, "pairs", k=4) == (2, 2)
    assert m.score(log.entries, "freq") == (0, 2)            # absent in round 3: a miss
    assert m.score(log.entries, "nobody") == (0, 2)
    near = m.PredictionLog()
    near.commit(1.0, {"p": [(S("run_tests", "Terminal", "other_repo"), 0.9)]})
    near.reveal(2.0, RUN)                                    # same action and app, other object
    assert m.score(near.entries, "p") == (0, 1)
    assert m.top_k([["a", "b", "c", 0.1], ["d", "e", "f", 0.7], ["g", "h", "i", 0.1]], 2) == \
        [["d", "e", "f"], ["a", "b", "c"]]


def test_g1_matches_the_paper_arithmetic():
    assert m.effective_n(800, 24, 0.05) == pytest.approx(800 / 2.15)     # about 372
    assert m.effective_n(800, 1, 0.3) == 800
    for args in ((800, 0.5, 0.05), (800, 24, -0.1), (800, 24, 1.1)):
        with pytest.raises(ValueError):
            m.effective_n(*args)
    # §118.13: an observed rate of about 44.2% passes, and below about 35.9% fails.
    assert m.g1_verdict(354, 800) == "pass"
    assert m.g1_verdict(353, 800) == "inconclusive"
    assert m.g1_verdict(320, 800) == "inconclusive"                      # exactly 40% observed
    assert m.g1_verdict(288, 800) == "inconclusive"
    assert m.g1_verdict(287, 800) == "fail"
    lo, hi = m.g1_bounds(400, 800, 1, 0.0)
    assert lo == pytest.approx(0.5 - 1.645 * (0.25 / 800) ** 0.5) and hi == pytest.approx(1 - lo)
    for hits, n in ((0, 0), (-1, 10), (11, 10)):
        with pytest.raises(ValueError):
            m.g1_bounds(hits, n, 24, 0.05)


def test_random_logs_against_a_model():
    rng = random.Random(118_1)
    steps = [S(a, b, c) for a in "ab" for b in "xy" for c in "12"]
    for _ in range(40):
        log, hits, scored, t = m.PredictionLog(), 0, 0, 0.0
        for _ in range(rng.randint(1, 12)):
            guess = rng.sample(steps, rng.randint(0, 5))
            ps = [rng.random() for _ in guess]
            total = sum(ps) or 1.0
            rows = [(s, p / total * 0.95) for s, p in zip(guess, ps)]
            t += rng.uniform(0.1, 9)
            log.commit(t, {"p": rows})
            actual, kind = rng.choice(steps), rng.choice(["actionable"] * 3 + ["correction"])
            t += rng.uniform(0.1, 9)
            log.reveal(t, actual, kind=kind)
            if kind == "actionable":
                scored += 1
                best = sorted(range(len(rows)), key=lambda i: -rows[i][1])[:3]
                hits += actual in [rows[i][0] for i in best]
        assert m.verify(log.entries) is None
        assert m.score(log.entries, "p") == (hits, scored)
        i = rng.randrange(len(log.entries))
        bad = copy.deepcopy(log.entries)
        bad[i]["body"]["ts"] = bad[i]["body"]["ts"] + 0.001
        assert m.verify(bad) == i
