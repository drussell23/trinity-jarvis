"""Tests for Exercise 10.1. Run: pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_1"""
from __future__ import annotations

import copy
import random

import pytest

from _exlib import load

m = load("ex_10_1_ascii_gate")

ARABIC_FA, CYR_A, GREEK_O = "ف", "а", "ο"


def test_split_lines():
    assert m.split_lines("") == []
    assert m.split_lines("a\nb\n") == ["a", "b"]
    assert m.split_lines("a\r\nb") == ["a", "b"]
    assert m.split_lines("a\n\nb\n\n") == ["a", "", "b", ""]
    assert m.split_lines("x\x0cy z\n") == ["x\x0cy z"]   # only "\n" breaks a line


def test_repair_heals_punctuation_but_not_letters():
    # The requirements.txt em-dash artefact that motivated auto-repair, next to the rapidfuzz typo.
    text = "# pinned — do not bump\nrapidf" + ARABIC_FA + "uzz==3.0\n"
    fixed, n = m.repair_content(text)
    assert fixed == "# pinned - do not bump\nrapidf" + ARABIC_FA + "uzz==3.0\n" and n == 1
    assert m.repair_content("plain ascii\n") == ("plain ascii\n", 0)
    assert m.repair_content("") == ("", 0)
    assert m.repair_content("café") == ("café", 0)          # a letter: nothing to repair
    assert m.repair_content("a…b→c‡") == ("a...b->c++", 3)  # one codepoint can become several


def test_repair_leaves_original_lines_alone():
    original = "# Section § 6 — kept\nx = 1\n"
    content = "# Section § 6 — kept\nx = 1\n# new — line\r\n"
    fixed, n = m.repair_content(content, original)
    assert fixed == "# Section § 6 — kept\nx = 1\n# new - line\r\n"
    assert n == 1
    # Without an original, every mapped codepoint is repaired.
    assert m.repair_content(content)[1] == 3


def test_scan_text_positions_and_limit():
    text = "ab\nc" + CYR_A + "d\né"
    got = m.scan_text(text, "f.txt")
    assert got == [m.Bad("f.txt", 4, 0x430, 2, 2), m.Bad("f.txt", 7, 0xE9, 3, 1)]
    assert m.scan_text(text, limit=1) == [m.Bad("?", 4, 0x430, 2, 2)]
    assert m.scan_text(text, limit=0) == [] and m.scan_text("") == [] and m.scan_text(None) == []


def test_scan_python_allows_strings_and_comments_only():
    src = ('# café comment\n'
           's = "naïve"\n'
           'def f' + CYR_A + '():\n'
           '    return 1\n')
    got = m.scan_python(src, "m.py")
    assert len(got) == 1
    b = got[0]
    assert (b.codepoint, b.line, b.column) == (0x430, 3, 6)
    assert src[b.offset] == CYR_A                                 # the offset is the true index
    assert m.scan_python("x = 1\n") == []


def test_scan_python_offsets_survive_exotic_separators():
    # U+2028 inside a comment is allowed, but it must not shift where later offenders are reported.
    src = "# a b\nimport os\nf" + CYR_A + " = 1\n"
    (b,) = m.scan_python(src, "m.py")
    assert (b.line, b.column) == (3, 2) and src[b.offset] == CYR_A


def test_scan_python_falls_back_on_broken_source():
    src = 's = """unterminated ' + GREEK_O + '\n'
    got = m.scan_python(src, "m.py")                            # TokenError -> whole-content scan
    assert [b.codepoint for b in got] == [0x3BF]
    assert m.scan_file(src, "notes.txt") == m.scan_text(src, "notes.txt")
    assert m.scan_file(src, "m.py") == got


def test_check_repairs_in_place_and_rejects_letters():
    cand = {"file_path": "requirements.txt", "full_content": "# —\nrapidf" + ARABIC_FA + "uzz\n"}
    ok, samples = m.check(cand)
    assert not ok and [s.codepoint for s in samples] == [0x641]
    assert cand["full_content"].startswith("# -\n") and cand["_ascii_repair_count"] == 1
    clean = {"file_path": "a.py", "full_content": 'x = "—"\n'}
    assert m.check(clean) == (True, []) and clean["full_content"] == 'x = "-"\n'
    raw = {"file_path": "a.txt", "raw_content": "ok—"}
    assert m.check(raw, auto_repair=False)[0] is False and raw["raw_content"] == "ok—"


def test_check_multi_file_cannot_hide_behind_a_clean_first_file():
    cand = {"files": [{"file_path": "a.py", "full_content": "x = 1\n"},
                      {"file_path": "b.py", "full_content": "y" + CYR_A + " = 2\n"}]}
    ok, samples = m.check(cand, original="y" + CYR_A + " = 2\n")   # no excusal for multi-file
    assert not ok and samples[0].file_path == "b.py"
    empty_files = {"files": [{"file_path": "a.py", "full_content": ""}], "file_path": "c.txt",
                   "full_content": "é"}
    assert m.check(empty_files)[0] is False                        # falls through to single-file


def test_check_excuses_what_the_original_carried():
    original = "name: José\nversion: 1\n"
    cand = {"file_path": "meta.yaml", "full_content": original + "extra: 2\n"}
    assert m.check(cand, original) == (True, [])
    cand2 = {"file_path": "meta.yaml", "full_content": original + "own" + CYR_A + "er: x\n"}
    ok, samples = m.check(cand2, original)
    assert not ok and [s.line for s in samples] == [3]


def test_sample_cap_does_not_decide_the_verdict():
    # Five excused codepoints on an unchanged line used to fill the sample cap (Exercise 10.2).
    original = "# Maintainer: José Müller Ñúñez\nrequests==2.31\n"
    cand = {"file_path": "requirements.txt", "full_content": original + "rapidf" + ARABIC_FA + "uzz==3.0\n"}
    ok, samples = m.check(cand, original)
    assert not ok and [(s.line, s.codepoint) for s in samples] == [(3, 0x641)]
    many = {"file_path": "x.txt", "full_content": GREEK_O * 9}
    ok, samples = m.check(many, max_samples=5)
    assert not ok and len(samples) == 5
    assert len(m.check(dict(many), max_samples=0)[1]) == 9


@pytest.mark.parametrize("sep", ["\x0c", " ", "\x1e", "\x85"])
def test_excusal_cannot_be_shifted_by_a_line_separator(sep):
    original = "import os\nx = 1\n"
    for path, first in (("m.py", "# a" + sep + "b\n"), ("req.txt", "a" + sep + "b\n")):
        cand = {"file_path": path, "full_content": first + "import os\nf" + CYR_A + " = 1\n"}
        ok, samples = m.check(cand, original)
        assert not ok and (3, 0x430) in [(s.line, s.codepoint) for s in samples], (path, repr(sep))


def _model_ok(text: str) -> bool:
    return all(ord(c) < 128 or ord(c) in m.REPAIR_MAP for c in text)


def test_random_text_files_against_a_simple_model():
    rng = random.Random(1010)
    alphabet = list("abc =\n#") + ["—", "§", " ", "→", CYR_A, "é", GREEK_O]
    for _ in range(400):
        text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        cand = {"file_path": "notes.md", "full_content": text}
        ok, samples = m.check(copy.deepcopy(cand))
        assert ok == _model_ok(text), repr(text)
        want = [i for i, c in enumerate(text.translate(m.REPAIR_MAP)) if ord(c) > 127][:5]
        assert [s.offset for s in samples] == want


# ---- oracle: the real gate on the same inputs -------------------------------------------------

def _real():
    return pytest.importorskip("backend.core.ouroboros.governance.ascii_strict_gate")


@pytest.mark.oracle
def test_oracle_constants():
    g = _real()
    assert m.REPAIR_MAP == g._UNICODE_REPAIR_MAP
    assert m.DEFAULT_MAX_SAMPLES == g._DEFAULT_MAX_SAMPLES and m.MAX_SCAN_CHARS == g._MAX_SCAN_BYTES


@pytest.mark.oracle
def test_oracle_agrees_where_the_real_gate_is_sound():
    """No exotic separators and at most five offenders: there the real gate and the exercise agree."""
    g = _real()
    rng = random.Random(58)
    pieces = ["x = 1\n", "import os\n", "# note — here\n", 's = "café"\n', "f" + CYR_A + " = 2\n",
              "# § 6\n", "def g():\n    return 0\n", "y = 3  # →\n", "z" + GREEK_O + " = 4\n"]
    compared = 0
    for _ in range(300):
        lines = [rng.choice(pieces) for _ in range(rng.randint(1, 5))]
        orig_lines = [rng.choice(pieces) for _ in range(rng.randint(0, 4))]
        original = "".join(orig_lines) if rng.random() < 0.6 else None
        path = rng.choice(["m.py", "requirements.txt"])
        cand = {"file_path": path, "full_content": "".join(lines)}
        c1, c2 = copy.deepcopy(cand), copy.deepcopy(cand)
        ok1, s1 = m.check(c1, original)
        ok2, _, s2 = g.AsciiStrictGate(enabled=True, auto_repair=True).check(c2, original=original)
        if len(g.scan_candidate(c2, max_samples=-1)) > 5:
            continue
        compared += 1
        assert c1 == c2, (cand, original)
        assert ok1 == ok2
        assert [(b.offset, b.codepoint, b.line, b.column) for b in s1] == \
            [(b.offset, b.codepoint, b.line, b.column) for b in s2]
    assert compared > 200


@pytest.mark.oracle
def test_oracle_scan_python_matches_on_plain_sources():
    g = _real()
    src = '# café\ns = "naïve"\ndef f' + CYR_A + '():\n    return x' + GREEK_O + '\n'
    assert [(b.offset, b.codepoint, b.line, b.column) for b in m.scan_python(src, "m.py")] == \
        [(b.offset, b.codepoint, b.line, b.column) for b in g.scan_content_token_aware(src, "m.py", -1)]
    broken = 's = """x' + GREEK_O
    assert [b.offset for b in m.scan_python(broken)] == [b.offset for b in g.scan_content_token_aware(broken, "?", -1)]
