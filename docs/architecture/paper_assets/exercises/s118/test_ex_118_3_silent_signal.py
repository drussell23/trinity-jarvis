"""Tests for Exercise 118.3. Run: pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_3"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_118_3_silent_signal")
E = m.Event


def opened(t=0, n=3, session=True):
    """A detector with a session and a card 'k' of n options opened at time t."""
    d = m.SilentSignal(step_ms=600, settle_ms=400)
    d.run([E(t, "session", session), E(t, "card", ("k", n))])
    return d


def test_lit_steps_from_none_through_the_options_and_round():
    assert [m.lit(t, 3, 600) for t in (0, 599, 600, 1199, 1200, 1800, 2399, 2400)] == \
        [0, 0, 1, 1, 2, 3, 3, 0]
    assert m.lit(10_000, 1, 1000) == 0 and m.lit(1000, 1, 1000) == 1
    for args in ((0, 0, 600), (0, 3, 0), (-1, 3, 600)):
        with pytest.raises(ValueError):
            m.lit(*args)


def test_release_chooses_what_is_lit():
    d = opened()
    assert d.run([E(1000, "down"), E(1000 + 1300, "up")]) == [("choose", "k", 2)]
    assert d.run([E(3000, "down"), E(3100, "up")]) == []           # the card closed after one act
    d = opened()
    assert d.run([E(500, "down"), E(700, "up")]) == [("none", "k")]  # released on "none"
    d = opened(n=2)
    assert d.run([E(500, "down"), E(500 + 1800, "up")]) == [("none", "k")]   # went round


def test_idle_never_commands():
    d = m.SilentSignal()
    d.feed(E(0, "session", True))
    assert d.run([E(10, "down"), E(5000, "up"), E(6000, "down"), E(6600, "up")]) == []
    d = opened()
    assert d.run([E(1000, "down", synthetic=True), E(2000, "up", synthetic=True)]) == []
    d = opened()
    out = d.run([E(1000, "down"), E(1700, "up", synthetic=True), E(2000, "up")])
    assert out == [("choose", "k", 1)]                             # only the real release counts
    with pytest.raises(ValueError):
        d.feed(E(10, "session", True))                             # time went back
    with pytest.raises(ValueError):
        d.feed(E(3000, "wink"))


def test_other_keys_and_list_changes_cancel():
    d = opened()
    assert d.run([E(1000, "down"), E(1500, "key"), E(2000, "up")]) == [("cancel", "k")]
    assert d.card == ("k", 3)                                      # the card stays open
    assert d.run([E(3000, "down"), E(3700, "up")]) == [("choose", "k", 1)]
    d = opened()
    assert d.run([E(1000, "down"), E(1300, "list", 2), E(2000, "up")]) == [("cancel", "k")]
    d.feed(E(2500, "list", 2))
    assert d.run([E(2700, "down"), E(3400, "up")]) == []           # 200 ms after the change
    assert d.run([E(3500, "down"), E(4200, "up")]) == [("choose", "k", 1)]   # 1000 ms: fine
    d = opened()
    d.feed(E(1000, "list", 2))
    assert d.run([E(1400, "down"), E(2100, "up")]) == [("choose", "k", 1)]   # exactly 400 ms
    d = opened()
    assert d.run([E(1000, "down"), E(1200, "card", ("k2", 2))]) == [("cancel", "k")]
    d = opened()
    assert d.run([E(1000, "down"), E(1500, "close"), E(2000, "up")]) == []
    with pytest.raises(ValueError):
        opened().feed(E(1, "card", ("bad", 0)))


def test_no_session_means_nothing_commits():
    d = opened(session=False)
    assert d.run([E(1000, "down"), E(1700, "up")]) == [("refused", "k", "no owner session")]
    d = opened(session=False)
    assert d.run([E(1000, "down"), E(1100, "up")]) == [("none", "k")]   # dismissing is allowed
    d = opened()
    assert d.run([E(1000, "down"), E(1200, "session", False), E(1700, "up")]) == \
        [("refused", "k", "no owner session")]


def test_stop_disarms_and_only_owner_proof_resumes():
    d = opened()
    assert d.run([E(1000, "down"), E(1100, "stop"), E(1800, "up")]) == [("stopped",)]
    assert d.run([E(2000, "card", ("k3", 2)), E(3000, "down"), E(3700, "up")]) == []
    assert d.feed(E(4000, "resume", False)) == [("resume_refused",)]
    assert d.run([E(4100, "card", ("k4", 2)), E(5000, "down"), E(5700, "up")]) == []
    assert d.feed(E(6000, "resume", True)) == [("resumed",)]
    assert d.run([E(6100, "card", ("k5", 2)), E(7000, "down"), E(7700, "up")]) == \
        [("choose", "k5", 1)]
    assert m.SilentSignal().feed(E(0, "stop")) == [("stopped",)]   # works with no card


def _random_stream(rng, with_cards=True, real=True):
    kinds = ["down", "up", "up", "key", "list", "close", "session", "stop", "resume"]
    if with_cards:
        kinds += ["card", "card"]
    t, out = 0, []
    for _ in range(rng.randint(5, 60)):
        t += rng.choice([0, 50, 300, 700, 1500])
        k = rng.choice(kinds)
        arg = {"card": (f"c{rng.randrange(3)}", rng.randint(1, 4)), "list": rng.randint(1, 4),
               "session": rng.random() < 0.7, "resume": rng.random() < 0.5}.get(k)
        out.append(E(t, k, arg, synthetic=(not real) or rng.random() < 0.2))
    return out


def test_random_streams_keep_the_safety_invariants():
    rng = random.Random(118_3)
    for _ in range(300):
        assert not [o for o in m.SilentSignal().run(_random_stream(rng, with_cards=False))
                    if o[0] in ("choose", "none", "refused")]       # no card: nothing listens
        assert not [o for o in m.SilentSignal().run(_random_stream(rng, real=False))
                    if o[0] in ("choose", "none", "refused")]       # program-made only: nothing
        d = m.SilentSignal()
        for ev in _random_stream(rng):
            before_session, before_card, before_hold = d.session, d.card, d.hold_from
            out = d.feed(ev)
            for o in out:
                if o[0] == "choose":
                    assert ev.kind == "up" and not ev.synthetic and before_session
                    assert o[1] == before_card[0]
                    assert o[2] == m.lit(ev.t - before_hold, before_card[1], d.step_ms) >= 1
            if out and out[0][0] in ("choose", "none", "refused"):
                assert d.card is None and d.hold_from is None       # one act per card
