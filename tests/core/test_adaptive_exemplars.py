"""One index of labelled examples that says only what it has earned.

The embedder here is a stand-in that places each test wording where the test
says (a direction for "work", one for "direct", and how far a wording leans
to each): no model is loaded, and nothing is read from or written to the
operator's folders.
"""
from __future__ import annotations

import asyncio
import math
import threading
import types

import numpy as np
import pytest

from backend.core import adaptive_exemplars as ax
from backend.core.adaptive_exemplars import AdaptiveExemplarIndex, Definition, Exemplar
from backend.core.embedder import shared

WORK, DIRECT = "work", "direct"
DAY = 86400.0


class Placed:
    """``"w3"`` leans to work, ``"d7"`` to direct, ``"m2"`` to neither; the
    number makes each wording its own. Declared text (``"decl ..."``) lies
    off to one side, as a different register does."""

    def __init__(self):
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        out = []
        for text in texts:
            kind, n = text.split()[-1][0], int("".join(c for c in text if c.isdigit()) or 0)
            lean = {"w": (1.0, 0.0), "d": (0.0, 1.0), "m": (0.7, 0.7)}[kind]
            wobble = [math.sin(n * (i + 1)) * 0.25 for i in range(3)]
            register = 3.0 if text.startswith("decl") else 0.0
            out.append([lean[0] + wobble[0], lean[1] + wobble[1], wobble[2], register])
        return out


@pytest.fixture
def placed():
    return Placed()


@pytest.fixture
def make(tmp_path, placed):
    clock = {"now": 1000 * DAY}

    def build(name="q", **kw):
        kw.setdefault("clock", lambda: clock["now"])
        return AdaptiveExemplarIndex(name, (WORK, DIRECT), embed=placed.embed, model="placed",
                                     cache_dir=tmp_path / name / "cache", data_dir=tmp_path / name / "data", **kw)
    build.clock = clock
    build.root = tmp_path
    return build


def said(n_each, start=0, at=999 * DAY, step=60.0):
    """*n_each* work and as many direct wordings, arriving alternately."""
    out = []
    for i in range(n_each):
        out.append(Exemplar(f"w{start + i}", WORK, at + (2 * i) * step, ref=f"cw{start + i}"))
        out.append(Exemplar(f"d{start + i}", DIRECT, at + (2 * i + 1) * step, ref=f"cd{start + i}"))
    return out


# ------------------------------------------------------------------ asking never loads
def test_an_index_that_was_not_loaded_says_not_known_without_embedding(make, placed):
    index = make()
    assert not index.ready
    found = asyncio.run(index.classify("w1", WORK))
    assert (found.yes, found.why) == (False, "not loaded yet")
    assert index.decide([1.0, 0.0, 0.0, 0.0], WORK).why == "not loaded yet"
    assert placed.calls == []                                # nothing was embedded, nothing read


def test_a_live_lookup_embeds_off_the_loop_and_reads_only_ram(make, placed):
    index = make()
    index.load()
    index.admit_many(said(30))
    placed.calls.clear()
    threads = []
    real = placed.embed
    placed.embed = lambda texts: (threads.append(threading.current_thread()), real(texts))[1]
    index._embed_fn = placed.embed

    async def go():
        return await index.classify("w777", WORK), threading.current_thread()
    found, loop_thread = asyncio.run(go())
    assert found.yes and threads and all(t is not loop_thread for t in threads)
    assert placed.calls == [["w777"]]                        # the words asked about, and nothing else


# ------------------------------------------------------------------ cold start: quiet
def test_definitions_alone_decide_nothing(make):
    index = make()
    index.define([Definition("plan_trip", WORK, ("decl plans a trip w1",)),
                  Definition("tell_time", DIRECT, ("decl says the time d1",))])
    index.load()
    found = index.decide(index.vector("w5"), WORK)
    assert not found.yes and "no evidence" in found.why      # no spoken words to compare a spoken query with
    assert all(m is None for m in index.standing()["margin_needed"].values())


def test_a_few_turns_earn_no_margin(make):
    index = make()
    index.load()
    index.admit_many(said(3))                                # every one of them right, and still too few
    found = index.decide(index.vector("w50"), WORK)
    assert not found.yes and "no margin earned yet" in found.why
    assert found.margin > 0.3                                # it LOOKS like work; that is not enough


def test_while_nothing_is_earned_a_turns_words_are_not_even_embedded(make, placed):
    index = make()
    index.load()
    index.admit_many(said(3))
    placed.calls.clear()
    found = asyncio.run(index.classify("w50", WORK))
    assert not found.yes and "no margin earned yet" in found.why and placed.calls == []
    assert index.can_say(WORK) is False


def test_turns_of_one_kind_only_earn_nothing(make):
    """Forty requests to do something and not one question: nothing has shown
    what a question looks like, so nothing is told apart from one."""
    index = make()
    index.load()
    index.admit_many([Exemplar(f"w{i}", WORK, 999 * DAY + i, ref=f"c{i}") for i in range(40)])
    assert not index.decide(index.vector("w99"), WORK).yes
    assert not index.decide(index.vector("d99"), WORK).yes
    assert index.standing()["margin_needed"]["said:work"] is None


# ------------------------------------------------------------------ earned, then used
def test_enough_clean_turns_earn_a_margin_and_new_words_are_told_apart(make):
    index = make()
    index.load()
    index.admit_many(said(30))
    need = index.standing()["margin_needed"]["said:work"]
    assert need is not None and need > 0
    yes, no, between = (index.decide(index.vector(t), WORK) for t in ("w500", "d500", "m500"))
    assert yes.yes and "said: margin" in yes.why
    assert not no.yes and no.margin < 0
    assert not between.yes and between.why == "not clearly work"
    assert index.standing()["best_precision_shown"]["said:work"] >= 0.95


def test_turns_that_contradict_each_other_earn_nothing(make):
    """The same kind of words led to work half the time and to a plain answer
    the other half: no margin is right 95 times in 100, so none is earned."""
    index = make()
    index.load()
    mixed = [Exemplar(f"w{i}", WORK if i % 2 else DIRECT, 999 * DAY + i, ref=f"c{i}") for i in range(60)]
    index.admit_many(mixed + [Exemplar(f"d{i}", DIRECT, 999 * DAY + 100 + i, ref=f"e{i}") for i in range(30)])
    assert index.standing()["margin_needed"]["said:work"] is None
    assert not index.decide(index.vector("w900"), WORK).yes


def test_each_turn_is_tested_against_only_what_came_before_it(make):
    """One request said twenty ways, all AFTER the only contrary evidence, is
    twenty turns that each had something like them already kept -- but the
    first of them had nothing, and a turn tested against the others' later
    copies would have vouched for itself."""
    index = make()
    index.load()
    index.admit_many([Exemplar("d1", DIRECT, 990 * DAY, ref="first")])
    index.admit_many([Exemplar("w1", WORK, 991 * DAY, ref="alone")])
    snap = index._snap
    tested_first = snap.likeness(ax.SAID, snap.said[1], WORK, among=np.asarray([True, False]))
    assert tested_first is None                              # nothing of its own kind came before it
    index.admit_many([Exemplar(f"w{i}", WORK, 992 * DAY + i, ref=f"c{i}") for i in range(2, 22)])
    assert index.standing()["margin_needed"]["said:work"] is None     # one direct turn is not proof


def test_turns_never_tested_against_the_other_kind_earn_nothing(make):
    """Thirty requests, then thirty questions: when each request arrived
    there was no question to mistake it for, so none of them was ever
    tested. (Held out against ALL the others, each would have passed.)"""
    index = make()
    index.load()
    index.admit_many([Exemplar(f"w{i}", WORK, 990 * DAY + i, ref=f"cw{i}") for i in range(30)]
                     + [Exemplar(f"d{i}", DIRECT, 995 * DAY + i, ref=f"cd{i}") for i in range(30)])
    assert index.standing()["margin_needed"]["said:work"] is None
    assert not index.decide(index.vector("w500"), WORK).yes


def _calibrated(make, monkeypatch, margins):
    """The margins an index earns when its exemplars test as *margins* says:
    ``[(margin for "work", is work)]``, oldest first."""
    index = make()
    index.load()
    index.admit_many([Exemplar(f"{'w' if is_work else 'd'}{i}", WORK if is_work else DIRECT, 990 * DAY + i,
                               ref=f"c{i}") for i, (_m, is_work) in enumerate(margins)])
    snap = index._snap
    rows = {tuple(snap.said[i].tolist()): m for i, (m, _w) in enumerate(margins)}

    def likeness(self, kind, vector, label, among=None):
        if kind != ax.SAID:
            return None
        margin = rows[tuple(vector.tolist())]
        return (margin, 0.0) if label == WORK else (0.0, margin)
    monkeypatch.setattr(ax._Snapshot, "likeness", likeness)
    needed, shown = index._calibrate(snap, [h[2] for h in index._pool.values()])
    return needed[(ax.SAID, WORK)], shown[(ax.SAID, WORK)]


def test_turns_at_the_same_margin_are_judged_together(make, monkeypatch):
    """Sixty requests well clear, then one request and five questions all at
    exactly 0.5: saying "work" from 0.5 up would have been wrong five times.
    The margin is not earned by the request that happened to be counted
    before the questions it is tied with."""
    margins = ([(1.0 + i / 100.0, True) for i in range(60)] + [(0.5, True)] + [(0.5, False)] * 5
               + [(-0.5, False)] * 55)
    needed, shown = _calibrated(make, monkeypatch, margins)
    assert needed == pytest.approx(1.0) and shown >= 0.95


def test_a_margin_that_is_not_positive_is_never_earned(make, monkeypatch):
    """Every request scored BELOW zero (less like work than like a question)
    and every question lower still: "say work from -0.1 up" would have been
    right every time, and is not a margin."""
    needed, shown = _calibrated(make, monkeypatch, [(-0.1, True)] * 60 + [(-0.5, False)] * 60)
    assert math.isinf(needed) and shown == 0.0


def test_a_label_is_as_like_some_words_as_its_closest_few_not_its_average(make):
    """"Work" covers many unlike requests. Words that match two of them
    closely are like work, however unlike they are to the other twenty."""
    index = make(neighbours=2)
    index.load()
    index.admit_many([Exemplar("print the invoice w1", WORK, 1.0), Exemplar("print the receipt w2", WORK, 2.0)]
                     + [Exemplar(f"some other errand d{i}", WORK, 10.0 + i) for i in range(20)]
                     + [Exemplar(f"a plain answer m{i}", DIRECT, 50.0 + i) for i in range(5)])
    snap = index._snap
    mine, rest = snap.likeness(ax.SAID, index.vector("print the order w9"), WORK)
    assert mine > 0.9 and mine > rest                         # its two nearest, not the mean of twenty-two
    alone = make("one", neighbours=1)
    alone.load()
    alone.admit_many([Exemplar("w1", WORK, 1.0), Exemplar("d1", WORK, 2.0), Exemplar("m1", DIRECT, 3.0)])
    nearest = float(max(alone._snap.said @ alone.vector("w9")))
    assert alone._snap.likeness(ax.SAID, alone.vector("w9"), WORK)[0] == pytest.approx(nearest)


# ------------------------------------------------------------------ old evidence fades
def test_evidence_that_is_no_longer_confirmed_stops_counting(make):
    index = make(half_life_s=30 * DAY)
    index.load()
    index.admit_many(said(30))
    assert index.decide(index.vector("w500"), WORK).yes
    make.clock["now"] += 400 * DAY                           # over a year with nothing new
    index.admit_many([Exemplar("d9999", DIRECT, make.clock["now"], ref="late")])
    assert index.standing()["margin_needed"]["said:work"] is None
    assert not index.decide(index.vector("w500"), WORK).yes


def test_each_label_keeps_its_newest_wordings_only(make):
    index = make(pool_per_label=5)
    index.load()
    index.admit_many(said(12))
    standing = index.standing()["said"]
    assert standing == {WORK: 5, DIRECT: 5}
    assert index.refs() == {f"c{k}{i}" for k in "wd" for i in range(7, 12)}      # the oldest went first


def test_the_same_words_said_again_are_one_exemplar_with_their_latest_meaning(make):
    index = make()
    index.load()
    assert index.admit(Exemplar("Open  the report w1", WORK, 10.0, ref="a")) is True
    assert index.admit(Exemplar("open the report w1", DIRECT, 20.0, ref="b")) is False      # not a new wording
    assert index.standing()["said"] == {WORK: 0, DIRECT: 1} and index.refs() == {"b"}
    index.admit(Exemplar("open the report w1", WORK, 5.0, ref="c"))                         # older than what is kept
    assert index.refs() == {"b"}


# ------------------------------------------------------------------ what is kept, and where
def test_what_is_kept_is_vectors_never_words(make):
    index = make()
    index.load()
    index.admit_many([Exemplar("call my sister about the hospital visit w1", WORK, 10.0, ref="cmd-1"),
                      Exemplar("thanks d1", DIRECT, 11.0, ref="cmd-2")])
    assert index.save() is True and index.save() is False     # unchanged: not written again
    blob = b"".join(p.read_bytes() for p in (make.root / "q").rglob("*") if p.is_file())
    assert b"cmd-1" in blob and b'"label": "work"' in blob    # readable: its source and what it was
    for word in ("sister", "hospital", "thanks"):
        for coded in (word.encode("utf-8"), word.encode("utf-16-le"), word.encode("utf-32-le")):
            assert coded not in blob


def test_kept_exemplars_come_back_and_another_model_s_are_not_used(make, tmp_path, placed):
    index = make()
    index.load()
    index.admit_many(said(30))
    index.save()
    again = make()
    assert again.load() == 60 and again.decide(again.vector("w500"), WORK).yes
    other = AdaptiveExemplarIndex("q", (WORK, DIRECT), embed=placed.embed, model="another-model",
                                  cache_dir=tmp_path / "q" / "cache", data_dir=tmp_path / "q" / "data")
    assert other.load() == 0                                  # vectors of one model mean nothing to another
    assert len(other.orphans) == 60 and other.orphans["cw3"] == (WORK, ())
    kept = tmp_path / "q" / "data" / "said.npz"
    before = kept.read_bytes()
    other.admit_many(said(1, start=90))
    assert other.save() is False and kept.read_bytes() == before     # not written over what is still to be learned
    other.orphans = {}
    assert other.save() is True


class _Shared:
    """Stands for shared.client()."""

    def __init__(self, placed):
        self.placed, self.asked, self.digest, self.up = placed, [], "one", True

    def space_digest(self):
        """The space's name is in the model's files: the embedder need not be up for it."""
        if self.digest is None:
            raise shared.Unavailable("no model here")
        return self.digest

    def embed_named(self, texts, lane):
        if not self.up:
            raise shared.Unavailable("not now")
        self.asked.append((len(texts), lane))
        return self.placed.embed(texts), types.SimpleNamespace(digest=self.digest)


@pytest.fixture
def one(monkeypatch, placed):
    made = _Shared(placed)
    monkeypatch.setattr(shared, "client", lambda: made)
    monkeypatch.setattr(shared, "space_digest", made.space_digest)
    return made


def _on_the_shared_one(tmp_path):
    return AdaptiveExemplarIndex("s", (WORK, DIRECT), cache_dir=tmp_path / "c", data_dir=tmp_path / "d")


def test_a_live_question_goes_on_its_own_lane_and_the_rest_in_parts_on_the_other(one, tmp_path):
    index = _on_the_shared_one(tmp_path)
    index.load()
    index.admit_many(said(40))
    assert one.asked == [(32, ax.BACKGROUND), (32, ax.BACKGROUND), (16, ax.BACKGROUND)]
    one.asked.clear()
    index.vector("w1")
    assert one.asked == [(1, ax.INTERACTIVE)] and (ax.INTERACTIVE, ax.BACKGROUND) == (shared.INTERACTIVE, shared.BACKGROUND)


def test_what_was_kept_is_loaded_with_no_embedder_up(one, tmp_path):
    index = _on_the_shared_one(tmp_path)
    index.load()
    index.admit_many(said(30))
    index.save()
    again, one.up = _on_the_shared_one(tmp_path), False
    one.asked.clear()
    assert again.load() == 60 and again.orphans == {} and one.asked == []


def test_in_a_space_nobody_can_name_nothing_is_loaded_and_what_was_kept_stays(one, tmp_path):
    index = _on_the_shared_one(tmp_path)
    index.load()
    index.admit_many(said(30))
    index.save()
    again, one.digest = _on_the_shared_one(tmp_path), None
    with pytest.raises(shared.Unavailable):
        again.load()
    assert not again.ready and (tmp_path / "d" / "said.npz").exists()
    one.digest = "one"
    assert again.load() == 60 and again.orphans == {}


def test_vectors_of_another_space_are_never_mixed_in(one, tmp_path):
    index = _on_the_shared_one(tmp_path)
    index.load()
    index.admit_many(said(30))
    one.digest = "two"
    with pytest.raises(RuntimeError, match="another space"):
        index.vector("w1")
    assert not asyncio.run(index.classify("w1", WORK)).yes


def test_a_kept_file_that_cannot_be_read_starts_empty(make, tmp_path):
    index = make()
    index.load()
    (tmp_path / "q" / "data" / "said.npz").write_bytes(b"not an archive")
    assert make().load() == 0


def test_an_exemplar_is_dropped_when_its_source_no_longer_vouches_for_it(make):
    index = make()
    index.load()
    index.admit_many(said(30))
    assert index.keep_only(lambda ref: ref != "cw3") == 1     # that turn was found to hold a secret
    assert "cw3" not in index.refs() and index.standing()["said"][WORK] == 29
    assert index.keep_only(lambda ref: True) == 0


# ------------------------------------------------------------------ definitions
def test_definitions_are_embedded_once_and_again_only_when_their_text_changes(make, placed):
    defs = [Definition("plan_trip", WORK, ("decl plans a trip w1", "decl its arguments w2")),
            Definition("tell_time", DIRECT, ("decl says the time d1",))]
    index = make()
    assert index.define(defs) is True
    placed.calls.clear()
    assert make().define(defs) is False and placed.calls == []                 # another process: the cache
    relabelled = [Definition("plan_trip", DIRECT, defs[0].texts, ("measured",)), defs[1]]
    assert make().define(relabelled) is False and placed.calls == []           # a label is not its text
    changed = [Definition("plan_trip", WORK, ("decl plans a longer trip w1", "decl its arguments w2")), defs[1]]
    assert make().define(changed) is True
    cache = list((make.root / "q" / "cache").glob("declared-*.npy"))
    assert len(cache) == 1                                                     # what was declared before is gone


def test_a_definition_with_a_label_the_index_does_not_tell_apart_is_left_out(make):
    index = make()
    index.define([Definition("odd", "elsewhere", ("decl something w1",)),
                  Definition("tell_time", DIRECT, ("decl says the time d1",))])
    assert index.standing()["declared"] == {WORK: 0, DIRECT: 1}


def test_declared_text_is_held_to_the_same_proof_as_spoken(make):
    """Declared text that really does separate the turns earns its own
    margin from them; until there are turns it has none."""
    index = make()
    index.define([Definition("plan_trip", WORK, ("decl w1", "decl w2")),
                  Definition("tell_time", DIRECT, ("decl d1", "decl d2"))])
    index.load()
    assert index.standing()["margin_needed"]["declared:work"] is None
    index.admit_many(said(30))
    assert index.standing()["margin_needed"]["declared:work"] is not None
    found = index.decide(index.vector("w500"), WORK)
    assert set(found.by_kind) == {ax.SAID, ax.DECLARED}


# ------------------------------------------------------------------ never raises
def test_a_vector_that_cannot_be_scored_is_not_known(make):
    index = make()
    index.load()
    index.admit_many(said(30))
    found = index.decide([1.0, 2.0], WORK)                    # the wrong size
    assert not found.yes and "could not be scored" in found.why


def test_an_embedder_that_is_not_there_is_not_known(make):
    index = make()
    index.load()
    index.admit_many(said(30))
    index._embed_fn = lambda texts: None
    found = asyncio.run(index.classify("w5", WORK))
    assert not found.yes and "could not be embedded" in found.why


def test_an_index_tells_at_least_two_labels_apart(tmp_path):
    with pytest.raises(ValueError):
        AdaptiveExemplarIndex("q", ("only",), cache_dir=tmp_path, data_dir=tmp_path)
