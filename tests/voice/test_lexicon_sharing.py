"""One dictionary in the process, however often the recogniser's list is rebuilt.

2026-12-28 (measured): every rebuild made a new 209,284-word set, the tiers kept each one for
good under its ``id()``, and the neighbour cache -- keyed by that ``id()`` -- never had a hit:
about 8 MB a rebuild, 104 MB in seven spoken turns."""
from __future__ import annotations

import copy
import gc
import itertools
import os
import sys
import threading
import tracemalloc
from types import SimpleNamespace

import pytest

from backend.core import policy_file
from backend.voice import asr_bias_tiers as tiers
from backend.voice import public_vocabulary as pv

WORDS = 20000                        # the test dictionary's size: one copy of it is about a megabyte
ORDINARY = ["note", "node", "nose", "vote"]
NEAR_NOTE = frozenset({"node", "nose", "vote"})


def _name(i: int) -> str:
    """A made-up declared word, different for every *i* (letters only)."""
    return "zz" + "".join("qrstuvwxyz"[int(d)] for d in str(i))


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A dictionary of this test's own, the shipped ``asr_bias`` policy (a copy the test may change),
    and declared words the test says."""
    path = tmp_path / "words"
    made = ["".join(p) for p in itertools.islice(itertools.product("abcdefghijklmnop", repeat=4), WORDS)]
    path.write_text("\n".join(made + ORDINARY + ["Zebulon"]))
    real = policy_file.section
    sections = {"public_vocabulary": {"lexicon_path": str(path)}, "asr_bias": copy.deepcopy(dict(real("asr_bias")))}
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: sections[name] if name in sections else real(name, *a, **k))
    declared = {"words": frozenset({"jarvis"})}
    for source in ("_function_words", "_number_words", "_capability_words"):
        monkeypatch.setattr(pv, source, lambda: frozenset())
    monkeypatch.setattr(pv, "_agent_words", lambda: declared["words"])
    monkeypatch.setattr(pv, "_held", None, raising=False)            # no dictionary read yet, no view made
    monkeypatch.setattr(pv, "_view", None, raising=False)
    getattr(tiers, "_CACHE", SimpleNamespace(clear=lambda: None)).clear()
    tiers._said.clear()
    return SimpleNamespace(path=path, bias=sections["asr_bias"], declared=declared, sections=sections)


def big_sets() -> int:
    """How many sets as large as the dictionary are alive."""
    gc.collect()
    return sum(1 for found in gc.get_objects() if type(found) in (set, frozenset) and len(found) >= WORDS)


# ------------------------------------------------------------------ one dictionary
def test_however_often_the_list_is_rebuilt_one_dictionary_is_alive(world):
    for _ in range(6):
        words = tiers.lexicon()
        assert tiers.neighbour_words("note", words) == NEAR_NOTE
    del words
    assert big_sets() == 1


def test_a_hundred_rebuilds_with_new_declared_words_each_time_leave_nothing_behind(world):
    world.bias["cache_max_entries"] = 16
    found = tiers.policy()

    def rebuild(i):
        world.declared["words"] = frozenset({_name(i)})
        words = tiers.lexicon()
        assert tiers.neighbours("note", words) == 3 and tiers.collision("slack", words, found) == 0.0
    for i in range(20):
        rebuild(i)
    gc.collect()
    tracemalloc.start(1)
    settled = tracemalloc.get_traced_memory()[0]
    for i in range(20, 140):
        rebuild(i)
    gc.collect()
    grown = tracemalloc.get_traced_memory()[0] - settled
    tracemalloc.stop()
    one_copy = sys.getsizeof(pv.words().base)
    assert grown < one_copy / 4, f"{grown} bytes kept by 120 rebuilds (one copy of the dictionary is {one_copy})"
    assert big_sets() == 1
    stats = tiers.cache_stats()
    assert stats["size"] == stats["max_entries"] == 16 and stats["evictions"] > 100


def test_many_threads_asking_at_once_read_the_dictionary_once(world, monkeypatch):
    reads, real = [], pv._read_dictionary
    inner = []

    def read(path):
        reads.append(path)
        if len(reads) == 1:                                           # another thread asks while this one reads
            other = threading.Thread(target=lambda: inner.append(pv.words()))
            other.start()
            other.join(timeout=0.3)                                   # (it waits for this read: single flight)
            inner.append(other)
        return real(path)
    monkeypatch.setattr(pv, "_read_dictionary", read)
    start, got = threading.Barrier(6), []

    def ask():
        start.wait()
        got.append(pv.words())
    threads = [threading.Thread(target=ask) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads + [found for found in inner if isinstance(found, threading.Thread)]:
        thread.join()
    assert len(reads) == 1 and len(got) == 6
    assert all(words.base is got[0].base for words in got) and big_sets() == 1


def test_a_dictionary_that_changed_is_read_again_and_the_old_one_is_let_go(world):
    before = pv.words()
    assert "extra" not in before
    stamp = os.stat(world.path)
    world.path.write_text(world.path.read_text() + "\nextra")
    os.utime(world.path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 5_000_000_000))
    after = pv.words()
    assert "extra" in after and after.key != before.key and after.base is not before.base
    del before
    assert big_sets() == 1


def test_with_no_dictionary_the_declared_words_alone_are_the_vocabulary(world):
    world.sections["public_vocabulary"]["lexicon_path"] = str(world.path.parent / "not-there")
    words = pv.words()
    assert set(words) == {"jarvis"} and len(words.base) == 0 and pv.is_public("jarvis", words)
    assert not pv.is_public("note", words)


# ------------------------------------------------------------------ the layered view
def test_the_vocabulary_is_the_dictionary_and_the_declared_words_with_neither_copied(world):
    world.declared["words"] = frozenset({"jarvis", "friday", "note"})
    words = pv.words()
    assert words.delta == frozenset({"jarvis", "friday"})            # "note" is the dictionary's already
    assert len(words) == WORDS + len(ORDINARY) + 2 == len(set(words))
    assert "note" in words and "friday" in words and "zebulon" not in words and "Zebulon" not in words
    assert words == frozenset(words) and frozenset({"note", "jarvis"}) <= words
    assert words & {"note", "nowhere"} == frozenset({"note"}) and isinstance(words & {"note"}, frozenset)
    assert sys.getsizeof(words.delta) * 100 < sys.getsizeof(words.base)
    with pytest.raises(TypeError):
        hash(words)                                                   # its key says which it is, never its id
    for name in ("base", "delta", "key"):
        with pytest.raises(AttributeError):
            setattr(words, name, frozenset())                         # read-only


def test_the_key_says_what_the_vocabulary_holds_and_nothing_else(world):
    one = pv.words()
    assert pv.words() is one                                          # nothing changed: the same view
    world.declared["words"] = frozenset({"jarvis", "friday"})
    two = pv.words()
    assert two.base is one.base and two.key != one.key
    world.declared["words"] = frozenset({"friday", "note", "jarvis"})  # another order, and a word the dictionary has
    assert pv.words().key == two.key
    world.declared["words"] = frozenset({"jarvis"})
    assert pv.words().key == one.key                                  # back to what it was: the key it had
    plain, same, other = frozenset({"note", "node"}), frozenset({"node", "note"}), frozenset({"note", "nose"})
    assert pv.key_of(plain) == pv.key_of(same) != pv.key_of(other) and pv.key_of(two) == two.key
    assert pv.key_of(frozenset({"ab", "c"})) != pv.key_of(frozenset({"a", "bc"}))
    assert pv.key_of(("note", "node", "nose")) == pv.key_of(("nose", "node", "note"))  # whatever order they come in


def test_nothing_and_what_is_not_a_word_are_never_public(world, monkeypatch):
    from backend.core import spoken_names
    monkeypatch.setattr(spoken_names, "endings", lambda: ("s", "2", "-te"))     # whatever the endings say
    words = pv.words()
    assert pv.is_public("notes", words)
    assert pv.is_public("Note", words) and pv.is_public(" jarvis ", words)
    assert not any(pv.is_public(word, words) for word in ("", "   ", None, "4", "note2", "no-te"))


# ------------------------------------------------------------------ the cache
def test_a_rebuild_with_the_same_words_is_answered_from_the_cache(world):
    first = tiers.neighbour_words("note", tiers.lexicon())
    before = tiers.cache_stats()
    again = tiers.neighbour_words("note", tiers.lexicon())
    after = tiers.cache_stats()
    assert again == first == NEAR_NOTE
    assert after["hits"] == before["hits"] + 1 and after["misses"] == before["misses"] and before["misses"] > 0


def test_equal_lexicons_share_what_was_worked_out_and_different_ones_never_do(world):
    one, same, other = frozenset({"note", "node"}), frozenset({"node", "note"}), frozenset({"note", "nose"})
    assert tiers.neighbour_words("note", one) == frozenset({"node"})
    hits = tiers.cache_stats()["hits"]
    assert tiers.neighbour_words("note", same) == frozenset({"node"}) and tiers.cache_stats()["hits"] == hits + 1
    assert tiers.neighbour_words("note", other) == frozenset({"nose"})         # never the other lexicon's answer
    assert tiers._alphabet(one) == ("d", "e", "n", "o", "t") and tiers._alphabet(other) == ("e", "n", "o", "s", "t")
    assert tiers._spelling(one)[1]["od"] == ("e",) and "od" not in tiers._spelling(other)[1]
    before = tiers.cache_stats()
    assert tiers._spelling(same) == tiers._spelling(one) and tiers._alphabet(same) == tiers._alphabet(one)
    after = tiers.cache_stats()
    assert after["hits"] == before["hits"] + 4 and after["misses"] == before["misses"]   # worked out once, for both
    assert tiers.synthetic_names(3, one) == tiers.synthetic_names(3, same)


def test_the_cache_is_as_large_as_the_policy_says(world):
    assert tiers.cache_max_entries() == world.bias["cache_max_entries"] == tiers.policy()["cache_max_entries"]
    world.bias["cache_max_entries"] = 3
    words = tiers.lexicon()
    for word in ("note", "node", "nose", "vote", "aaaa"):
        tiers.neighbours(word, words)
    assert tiers.cache_stats()["size"] == 3 and tiers.cache_stats()["evictions"] == 3      # five words and the alphabet


@pytest.mark.parametrize("change", [lambda s: s.pop("cache_max_entries"), lambda s: s.update(cache_max_entries=0),
                                    lambda s: s.update(cache_max_entries=2.5), lambda s: s.update(cache_max_entries=True)])
def test_a_policy_with_no_cache_size_gives_no_tiers_and_keeps_nothing(world, change):
    change(world.bias)
    assert tiers.policy_or_none() is None and tiers.cache_max_entries() == 0
    words = tiers.lexicon()
    assert tiers.neighbour_words("note", words) == NEAR_NOTE == tiers.neighbour_words("note", words)
    assert tiers.cache_stats()["size"] == 0 and tiers.cache_stats()["hits"] == 0
