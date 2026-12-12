"""The spoken tier reads the same secrets as before, in time that follows the text.

2026-12-03: the kernel's event loop stood still 9.45 s with its thread inside
``spoken_secrets._cues`` (``loop-stalls.log``, capture 17). Measured on main:

* ``_cues`` read every token against every cue of the policy, building a list
  for each -- linear in the text, and most of the tier's cost;
* ``_repeats`` put together EVERY ending of the text's last number to see
  whether the text stops inside a known secret -- the square of the number's
  length (18.9 s for 64 000 characters of digits).

Both now do work that follows the text and not the policy's size. Redaction is
a privacy barrier, so the first thing held here is that NOTHING it finds
changed: the implementations main had are kept below, verbatim, and every text
the existing redaction tests use is read by both.

Work is counted in interpreter events (``sys.setprofile``), not seconds: the
count is the same on a loaded machine. (Seconds: ``test_redaction_loop_lag``.)
"""
from __future__ import annotations

import ast
import copy
import functools
import sys
from pathlib import Path
from typing import Any, Callable, FrozenSet, List

import pytest

from backend.core import policy_file
from backend.core.redaction import egress_redactor as er
from backend.core.redaction import spoken_secrets as ss

# --------------------------------------------------------------------------- main's implementations, verbatim
_MAIN_CUES = r'''
def _cues(toks: Sequence[_Tok], text: str, lex: _Lexicon) -> List[_Cue]:
    """Every cue in *toks*."""
    qualifiers = lex.code_qualifiers
    found: List[_Cue] = []
    for i, tok in enumerate(toks):
        if tok.opaque:
            continue
        low, prev, nxt = tok.low, _word(toks, i - 1), _word(toks, i + 1)
        if i and "\n" in text[toks[i - 1].end:tok.start]:
            prev = ""                                    # the word before a line break qualifies nothing
        if low in ("otp", "passcode", "passcodes"):
            found.append(_Cue(i, i, CODE, COMPACT))
        elif low in ("code", "codes"):
            # "<qualifier> code", "my code", "code:" at the start -- never "<other word> code".
            # ("one-time code", and in a field's name "verification_code": the
            # word before the joiner is the qualifier -- "error_code" has one,
            # and it is not a secret's.)
            before = prev if prev not in ("-", "_") else _word(toks, i - 2)
            if not before or before in qualifiers or before in _DETERMINERS or not before[0].isalnum():
                bare = not before or before in _DETERMINERS
                found.append(_Cue(i, i, CVV if before == "security" else CODE, COMPACT, bare))
            else:
                # "my test code", "the cabin code", "enter lobby code": a code
                # the speaker frames as theirs is a secret unless its kind is
                # one that never is. The cue begins at the kind: it is part of
                # the cue's name ("4815 is my test code"; "my test-code is").
                kind_at = i - 1 if prev == before else i - 2
                if before not in lex.benign_code_qualifiers and _framed(toks, kind_at, text):
                    found.append(_Cue(kind_at, i, CODE, COMPACT))
        elif low == "pin":
            # The noun: "my PIN", "PIN number", "PIN is" -- not "pin it to the board".
            if prev in _DETERMINERS or prev in qualifiers or nxt in ("number", "code", "is", ":", "was"):
                found.append(_Cue(i, i, CODE, COMPACT))
        elif low in ("cvv", "cvc", "cvv2"):
            # (Not "cv2": in a log that is OpenCV, and its version number is not a card's.)
            found.append(_Cue(i, i, CVV))
        elif low == "ssn" or (low == "social" and (nxt == "security" or prev in _DETERMINERS)):
            found.append(_Cue(i, i + 1 if nxt == "security" else i, SSN))
        elif low in ("routing", "account", "aba", "iban") and nxt in ("number", "numbers"):
            # "routing number", "account number": "routing" alone is a layer in a log.
            found.append(_Cue(i, i + 1, BANK))
        elif low == "card" and nxt == "number":
            found.append(_Cue(i, i + 1, CARD_SAID))
        # The policy's named cues: "password", "seed phrase", "maiden name" ...
        # (a possessive on the last word -- "the password's" -- is the cue too).
        for words, cls, kind in lex.cues:
            end = i + len(words) - 1
            if end >= len(toks) or any(toks[i + k].opaque for k in range(len(words))):
                continue
            said = [toks[i + k].low for k in range(len(words))]
            last = said[-1][:-2] if said[-1].endswith("'s") else said[-1]
            if said[:-1] == list(words[:-1]) and last == words[-1]:
                found.append(_Cue(i, end, kind, cls))
                break
    return found
'''

_MAIN_REPEATS = r'''
def _repeats(toks: Sequence[_Tok], runs: Sequence[_Run], text: str,
             known: FrozenSet[str]) -> List[Tuple[int, int, str]]:
    """Where *text* says again a secret another text named: the same digits
    (a whole run, or whole tokens of one), or the same words."""
    lex = _lexicon()
    digits = {k for k in known if k.isdigit() and len(k) >= lex.repeat_min_digits}
    words = [k for k in known if not k.isdigit() and len(k) >= lex.repeat_min_word_chars]
    found: List[Tuple[int, int, str]] = []
    longest = max((len(k) for k in digits), default=0)
    for run in runs:
        parts = run.parts
        for a in range(len(parts)):
            joined = ""
            for b in range(a, len(parts)):
                joined += parts[b][1]
                if len(joined) > longest:
                    break
                if joined in digits:
                    found.append((run.first if a == 0 else parts[a - 1][0] + 1, parts[b][0], REPEAT))
    # A text that ENDS inside a secret (a reply cut there): the digits it
    # ends on are the beginning of one, and go as the whole would.
    if runs and digits and all(not _is_word(tok) for tok in toks[runs[-1].last + 1:]):
        parts = runs[-1].parts
        for a in range(len(parts)):
            tail = "".join(d for _at, d, _hard in parts[a:])
            if len(tail) >= 2 and any(k.startswith(tail) and k != tail for k in digits):
                found.append((runs[-1].first if a == 0 else parts[a - 1][0] + 1, runs[-1].last, REPEAT))
                break
    if words:
        starts = {tok.start: i for i, tok in enumerate(toks)}
        ends = {tok.end: i for i, tok in enumerate(toks)}
        for said in words:
            # However it is cased or joined ("Blue Harbor", "blue-harbor", "BLUE_HARBOR").
            shape = r"[\s\-_]+".join(re.escape(part) for part in said.split())
            for m in re.finditer(shape, text, re.IGNORECASE):
                if m.start() in starts and m.end() in ends:      # whole tokens: not a piece of a longer word
                    found.append((starts[m.start()], ends[m.end()], REPEAT))
    return found
'''


def _main(source: str, name: str) -> Callable[..., Any]:
    """*name* as main had it, reading the module's own names as it did there."""
    scope = dict(vars(ss))
    exec(compile(source, f"<main:{name}>", "exec"), scope)  # noqa: S102 -- this file's own constant
    return scope[name]


main_cues = _main(_MAIN_CUES, "_cues")
main_repeats = _main(_MAIN_REPEATS, "_repeats")

# --------------------------------------------------------------------------- the texts the existing tests use
_HERE = Path(__file__).resolve().parent
_SOURCES = [_HERE / "test_spoken_numbers.py", _HERE / "test_spoken_names.py", _HERE / "test_memory_extraction.py",
            _HERE.parent / "governance" / "test_spoken_secrets.py",
            _HERE.parent / "governance" / "test_spoken_secret_values.py",
            _HERE.parent / "governance" / "test_egress_redactor.py"]


def _said_in_tests() -> List[str]:
    found = []
    for path in _SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and len(node.value.strip()) >= 4:
                found.append(node.value)
    return sorted(set(found))


def _corpus() -> List[str]:
    said = _said_in_tests()
    texts = list(said)
    for a, b in zip(said, said[1:]):
        texts.append(f"{a} {b}")                          # a cue at one text's end, a value at the next one's start
        texts.append(f"{a}\n{b}")
    texts += [t.upper() for t in said] + [f"{t} {t}" for t in said]
    return texts


CORPUS = _corpus()


@functools.lru_cache(maxsize=None)
def _named(text: str) -> FrozenSet[str]:
    return ss.values(text)


def _known_for(at: int) -> FrozenSet[str]:
    """What the texts around *at* name: said again in this one, or not."""
    found = set()
    for text in CORPUS[max(0, at - 2):at + 3]:
        found |= _named(text)
    return frozenset(found)


def test_the_corpus_is_what_the_existing_tests_say():
    assert all(path.is_file() for path in _SOURCES)
    assert len(_said_in_tests()) > 400 and len(CORPUS) > 2000


def test_every_cue_found_is_the_one_main_found():
    lex = ss._lexicon()
    with_cues = by_policy = 0
    for text in CORPUS:
        toks = ss._tokens(text)
        now, before = ss._cues(toks, text, lex), main_cues(toks, text, lex)
        assert now == before, text
        with_cues += bool(before)
        by_policy += any(c.cls not in (None, ss.COMPACT) for c in before)
    assert with_cues > 300 and by_policy > 100               # not an equality of nothings


def test_every_repeat_found_is_the_one_main_found():
    repeats = endings = 0
    for at, text in enumerate(CORPUS):
        known = _known_for(at)
        if not known:
            continue
        toks, runs = ss._read(text)
        now, before = ss._repeats(toks, runs, text, known), main_repeats(toks, runs, text, known)
        assert now == before, (text, known)
        repeats += bool(before)
        if at % 9:
            continue                                     # the endings below: for every ninth text
        for secret in sorted(k for k in known if k.isdigit())[:2]:
            # A text that stops inside the secret, at every place it can stop --
            # and one that stops after it, and one that goes on past it.
            for cut in (secret[:n] for n in range(1, len(secret) + 1)):
                for ending in (f"{text} {cut}", f"{text} {' '.join(cut)}", f"{text} 9{cut}", f"{text} {cut}7"):
                    toks, runs = ss._read(ending)
                    now = ss._repeats(toks, runs, ending, known)
                    assert now == main_repeats(toks, runs, ending, known), (ending, known)
                    endings += bool(now)
    assert repeats > 100 and endings > 100


ENDINGS = [
    # (what is known, the text): a text that stops inside a known number, or only seems to.
    ({"4815"}, "it is 99 99 48"), ({"4815"}, "it is 1 2 3 4 5 6 48"), ({"4815"}, "481"), ({"4815"}, "4 8 1"),
    ({"4815"}, "4"), ({"4815"}, "it is 4"), ({"4815"}, "99994815"), ({"4815"}, "9999 481"), ({"4815"}, "48 1"),
    ({"4815162342"}, "it is 12 34 56 78 90 12 34 56 78 4815 16"), ({"4815162342"}, "48151623 4"),
    ({"4815162342", "2468"}, "call 2468"), ({"4815162342", "2468"}, "call 99 2468"), ({"4815", "481"}, "say 481"),
    ({"4815162342", "2468"}, "call 24"), ({"4815162342", "2468"}, "2468 48"), ({"4815"}, "48 and then nothing"),
    ({"4815"}, "48."), ({"4815"}, "four eight"), ({"4815"}, "ninety nine four eight one"), ({"48151"}, "1 1 1 1 4815"),
]


def test_a_text_that_stops_inside_a_known_number_is_read_as_main_read_it():
    found = 0
    for known, text in ENDINGS:
        toks, runs = ss._read(text)
        now = ss._repeats(toks, runs, text, frozenset(known))
        assert now == main_repeats(toks, runs, text, frozenset(known)), (text, known)
        found += bool(now)
    assert 8 <= found < len(ENDINGS)                         # some stop inside one; some only seem to


def test_what_is_redacted_is_what_main_redacted(monkeypatch):
    """The whole redactor, both tiers, over every text -- then the same with
    main's two functions put back: the same text out, the same report."""
    def read(text: str, known: FrozenSet[str]):
        clean, report = er.redact_text(text, spoken=True, known=known)
        return clean, report.dropped, report.redactions, list(report.kinds), report.chars

    texts = CORPUS[::7]
    now = [read(text, _known_for(at * 7)) for at, text in enumerate(texts)]
    monkeypatch.setattr(ss, "_cues", main_cues)
    monkeypatch.setattr(ss, "_repeats", main_repeats)
    before = [read(text, _known_for(at * 7)) for at, text in enumerate(texts)]
    assert now == before
    assert sum(read[0] != text for read, text in zip(now, texts)) > 100


# --------------------------------------------------------------------------- a policy built to trip an index
def _policy_with(extra: List[dict]) -> Any:
    raw = copy.deepcopy(policy_file.section("egress")["spoken_secrets"])
    raw["cues"] = list(raw["cues"]) + extra
    return ss._compile(raw)


TRICKY = [
    {"words": ["master"], "class": ss.SHORT_ANSWER, "kind": "alone"},
    {"words": ["master", "password"], "class": ss.PASSWORD_CLASS, "kind": "two"},
    {"words": ["master", "key", "code"], "class": ss.COMPACT, "kind": "three"},
    {"words": ["master", "key", "phrase"], "class": ss.MNEMONIC, "kind": "three-b"},
    {"words": ["master", "password"], "class": ss.COMPACT, "kind": "two-again"},     # the first to say it stands
    {"words": ["master"], "class": ss.COMPACT, "kind": "alone-again"},
    {"words": ["vault's"], "class": ss.SHORT_ANSWER, "kind": "possessive-word"},
    {"words": ["key", "master"], "class": ss.SHORT_ANSWER, "kind": "ends-on-a-first-word"},
    # Words only a redaction marker says: what was taken out is read as nothing, and names nothing.
    {"words": ["master", "["], "class": ss.SHORT_ANSWER, "kind": "into-a-marker"},
    {"words": ["master", "[", "redacted"], "class": ss.SHORT_ANSWER, "kind": "into-a-marker"},
    {"words": ["vault", "is", "["], "class": ss.SHORT_ANSWER, "kind": "into-a-marker"},
]
TRICKY_TEXTS = [
    "the master password is blue harbor", "master key code 4815", "the master key phrase is apple banana cherry",
    "master", "my master is hunter2", "master key", "master key 4815", "the master's is hunter2",
    "the master password's blue harbor", "master key code's 4815", "master's password is x", "master password",
    "master key [REDACTED] code 4815", "key master is hunter2", "key master's hunter2", "master key master",
    "vault's is x", "vault's's is hunter2", "vault is hunter2", "master master password master key code master",
    "the password master key phrase", "MASTER KEY CODE 4815", "master\nkey code 4815", "master key\ncode 4815",
    "master zebra code 4815", "master zebra phrase apple banana", "master key zebra", "zebra key code 4815",
    "master [REDACTED] is x", "the master [REDACTED:spoken_password] is x", "vault is [REDACTED]", "master key code",
    "say master key", "say master",
]


def test_a_policy_whose_cues_share_words_reads_as_main_read_it():
    lex = _policy_with(TRICKY)
    kinds = set()
    for text in TRICKY_TEXTS + [f"{a} and {b}" for a in TRICKY_TEXTS for b in TRICKY_TEXTS[:6]]:
        toks = ss._tokens(text)
        now = ss._cues(toks, text, lex)
        assert now == main_cues(toks, text, lex), text
        kinds |= {c.kind for c in now}
    # ("vault's" is never one token, so its cue is never said: to both readings alike.)
    assert {"alone", "two", "three", "three-b", "ends-on-a-first-word"} <= kinds
    assert not {"two-again", "alone-again", "into-a-marker"} & kinds


# --------------------------------------------------------------------------- work that follows the text
def events(fn: Callable[..., Any], *args: Any) -> int:
    """How many interpreter events (calls and returns, Python and C) *fn* costs."""
    seen = [0]

    def count(_frame, _event, _arg):
        seen[0] += 1

    sys.setprofile(count)
    try:
        fn(*args)
    finally:
        sys.setprofile(None)
    return seen[0]


KNOWN = frozenset({"4815", "blue harbor", "4815162342", "hunter2", "999999999999999999999999"})
SHAPES = {
    "prose": "can you remind me what the plan was for the trip next week and the flight at nine ",
    "cues that name nothing": "my code my code the code code code pin pin number password pass word seed phrase ",
    "cues and values": "my door code is 4 8 1 5 and the password is blue harbor seven ",
    "one endless number": "4 8 1 5 1 6 2 3 4 2 one two three four five six seven eight nine ",
    "digits unbroken": "4815162342 ",
    "almost a known secret": "4 8 1 4 8 1 4 8 1 blue harbour blue harbo hunter 2 ",
    "links": "is is is is was was was the the the my my my 's 's ",
    "said backwards": "4815 is my code blue harbor is the password ",
    "possessives": "the password's the password's code's pin's ",
}


@pytest.mark.parametrize("shape", sorted(SHAPES))
def test_twice_the_text_is_about_twice_the_work(shape):
    unit = SHAPES[shape]
    once, twice = unit * (3000 // len(unit)), unit * (6000 // len(unit))
    for read in (lambda t: ss.spans(t), lambda t: ss.spans(t, KNOWN), lambda t: ss.values(t)):
        assert events(read, twice) <= 2.3 * events(read, once)


def test_a_number_as_long_as_the_text_is_read_in_work_that_follows_it():
    """Main's own reading of it grows as the square; this one does not."""
    unit = SHAPES["one endless number"]
    once, twice = unit * 30, unit * 60
    toks1, runs1 = ss._read(once)
    toks2, runs2 = ss._read(twice)
    assert events(ss._repeats, toks2, runs2, twice, KNOWN) <= 2.3 * events(ss._repeats, toks1, runs1, once, KNOWN)
    assert events(main_repeats, toks2, runs2, twice, KNOWN) > 3 * events(main_repeats, toks1, runs1, once, KNOWN)


def test_a_longer_policy_does_not_make_a_text_cost_more():
    """The cost of a token is the cues that could begin AT it -- not every cue."""
    text = "".join(SHAPES.values())
    toks = ss._tokens(text)
    lex = ss._lexicon()
    longer = _policy_with([{"words": [f"zq{n}", "word"], "class": ss.COMPACT, "kind": "unsaid"} for n in range(300)]
                          + [{"words": [f"zx{n}"], "class": ss.COMPACT, "kind": "unsaid"} for n in range(300)])
    assert ss._cues(toks, text, longer) == ss._cues(toks, text, lex)
    assert events(ss._cues, toks, text, longer) == events(ss._cues, toks, text, lex)
    assert events(main_cues, toks, text, longer) > 5 * events(main_cues, toks, text, lex)
