"""Secrets as people SAY them -- the spoken tier of the egress redactor.

``egress_redactor.redact_text`` was built for code: named assignments, token
shapes, entropy. Asked of speech it kept a verification code, a password, a
PIN, a card number and a Social Security number exactly as said (measured
2026-11-22), because nothing said aloud has the shape of an API key. This
module finds those; the redactor calls it (``redact_text(spoken=True)``), so
there is still ONE redactor and one marker format.

How it reads
------------

Speech recognition writes "four three nine one eight two", "4 3 9 1 8 2",
"double four", "oh one" and "439182" for the same code. So the text is read
through an INSPECTION VIEW: every run of number words and digit strings,
however spaced, becomes one string of digits that remembers where in the
original text it began and ended. Findings are spans of the ORIGINAL text;
what is replaced is exactly the run that was said.

A number said with a SCALE word is read as the cardinal it is: "four hundred
and eighty one" is 481, "one thousand five hundred and ninety nine" is 1599,
"two thousand twenty four" is 2024 -- one number, the "and" (and a
recogniser's stray "a") inside it part of it. Recognisers write digits said
quickly as cardinals ("4 8 1 9 2" came back as "four hundred and eighty one
nine two"), and read as separate runs the number was left half behind, its
digits padded with a scale's zeros ("400", "81"). Without a scale word
nothing changes: "forty eight fifteen ninety two" is 481592, pair by pair.

Two tiers, and the difference is what makes a number a secret:

* **Structural, no context needed** -- a payment card: 13 to 19 digits that
  pass the Luhn check and begin with a major industry identifier a bank card
  can have (ISO/IEC 7812-1: 2 to 6), written the way a card is: unbroken,
  digit by digit as it is read out, or in a card's own groups (fours; 4-6-5;
  4-6-4), and standing alone: never one side of a decimal point, a colon or
  a slash. A flight number, a price, a phone number, a duration in seconds
  with a long fraction is none of those things. (The last two were found,
  as false positives, in real files -- a memory file and its logs -- before
  the rule asked how the digits were grouped and what they were joined to.)
* **Anchored to what the speaker called it** -- a code, a PIN, a passcode, a
  CVV, a Social Security, routing, account or card number, a password or
  passphrase. A number is a secret here only because a cue beside it says
  so: "my verification code is 439182" is, "flight 439182" is not, and
  neither is "zip code 94103". A ``<word> code`` is a cue when:

  - the word names something a person authenticates to or opens
    (the policy's ``code_qualifiers``), or is only a determiner ("my code", "the
    code"); or
  - the speaker FRAMES it as a code of their own or one to enter -- "my
    test code", "the cabin code", "The operator's lobby code", "enter test code"
    -- and the word is not one of the kinds of code that are never a
    credential (the policy's ``benign_code_qualifiers``: zip, area, postal, country, error,
    status, exit, promo, colour ...). The open class is the SECRET one
    here: nobody can list every word a person puts before "code" for
    something they unlock with. 2026-11-23, live: "my test code is four
    eight one five nine two" was kept whole, because "test" was not on a
    list of secret words.

  A bare ``<word> code`` nobody frames ("error code 40401 on line 220",
  "source code 2024") is still left alone, as is ``<word>_code`` in a
  field's name unless the word is a secret one.

A cue names a number only when the sentence LINKS them: the number comes
straight after the cue ("enter the passcode 4391", "PIN number 4391"), or after its
"is" ("the code they just texted me is 439182"), or before it across an
"is" ("439182 is my verification code"). A colon or an equals sign links
only what stands right after the cue ("passcode: 4391"): the colon of some
later field does not. A cue with a number merely nearby names nothing:
"the gate code changed on 11/22", "my code expired, call 555 0123",
"loaded the password from the keychain, pid: 4391". The reach is bounded (``cue_window_words``) and
stays in its sentence. A self-correction stays inside it: "my code is 4 2,
wait, 4 3 9 1 8 2" loses both runs, because a run joined to the one before
it by nothing but correction words ("wait", "no", "sorry", "I mean") is the
same secret said again -- half of one is never left behind.

A recogniser writes a digit said alone as the word it sounds like: "four" as
"for", "two" as "to", "eight" as "ate", "one" as "won". Inside a number such
a word was always read as its digit ("four to nine"). At the EDGE of one it
was not -- and "my test code is for eight one five nine" (2026-11-23, live)
kept every digit: the "for" after "is" read as a word, so nothing linked the
cue to its number. Under a cue, and only there, a homophone that stands
directly against the number is part of it (:func:`_bridge`): before its
first digit ("is for eight one five nine"), or after its last when the
sentence ends there ("... one five nine for."). At most
``_BRIDGE_MOST`` of them on a side. With no cue, or with anything but a
number beside it, the word stays a word: "my plan is for tomorrow", "my code
is for the garage", "the code is 4391 for the door".

A secret is not always digits. "The door code is Blue Harbor", "my PIN is
Silver Moon", "enter the code Maple Leaf": a cue that can name a number can
name words too, and when no number is linked to it the WORDS it is linked to
go -- read by ONE value reader (:func:`_value_span`) whose shape is the cue's
CLASS, declared with the cue in the policy (``egress.spoken_secrets``):

* ``compact_secret`` -- a PIN, passcode, door or alarm code, passkey, safe
  word: a number, or else the words to the end of the sentence (a correction
  inside it, "Blue, sorry, Blue Harbor", goes with it), or the words before
  the cue across an "is" ("Blue Harbor is my door code");
* ``directional_sequence`` -- a combination: the numbers and the directions
  between them ("left 12 right 34, then left 56");
* ``mnemonic_sequence`` -- a recovery or seed phrase: every word of it, across
  commas and pauses, so no word of a 24-word phrase is left behind;
* ``short_answer`` -- a security answer, a maiden name;
* ``password`` -- a password or passphrase: after "password is" /
  "passphrase:" / "change my password to", to the end of the sentence.

A value is linked as a number is: after the cue's "is", ":" or "=", after
"to" when the sentence sets it, or straight after the cue when a verb of
entering stands before it ("use passcode Ocean Blue"). A BARE "the code is
..." about software is not a secret: when what follows is a software state
or a place ("the code is broken", "the code is in main.py": the policy's
``benign_code_predicates``) nothing goes -- only for the bare "code" cue;
"the door code is broken" still does, and "the code is Red Fox" does.

The words -- cue nouns, qualifiers, the benign lists, each class's bound --
are the policy's, not this file's. A section that is missing or malformed
RAISES (:class:`SpokenPolicyError`): every caller of this module fails closed
on a raise (the text is dropped, or the call refused), so a broken policy can
never mean an empty list that keeps every secret.

A secret named once is a secret wherever it is said again. "My code is 7 7
4 1 9 3" is answered "Entered 774193 for you", and nothing in the answer
calls it a code. So a caller that keeps several texts of one exchange asks
first what each holds (:func:`values`) and then reads every one of them
knowing all of it (``spans(text, known=...)``): the same digits, however
spaced or said ("four two nine one" is 4291), and the same words, however
cased or joined ("Blue Harbor" is "blue-harbor"), go from each -- as WHOLE
words only: a secret "red" takes "red", never the "red" in "credit".

Deterministic, no model, no I/O.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Sequence, Tuple

#: Bumped when what this module finds changes: a store scrubbed under an
#: older version is scrubbed again (``voice_memory``).
RULES_VERSION = "4"

CARD = "payment_card"
CODE = "spoken_code"
CVV = "spoken_cvv"
SSN = "spoken_ssn"
BANK = "spoken_bank_number"
CARD_SAID = "spoken_card_number"
PASSWORD = "spoken_password"
COMBINATION = "spoken_combination"
ANSWER = "spoken_secret_answer"
RECOVERY = "spoken_recovery_phrase"
#: A secret another text of the same exchange named (``spans(known=...)``).
REPEAT = "spoken_repeat"
#: The classes a cue's value is read by (module docstring).
COMPACT, DIRECTIONAL, MNEMONIC, SHORT_ANSWER, PASSWORD_CLASS = (
    "compact_secret", "directional_sequence", "mnemonic_sequence", "short_answer", "password")
CLASSES = (COMPACT, DIRECTIONAL, MNEMONIC, SHORT_ANSWER, PASSWORD_CLASS)


@dataclass(frozen=True)
class Span:
    """A secret in the original text: ``text[start:end]``, and what it is."""

    start: int
    end: int
    kind: str


# ---------------------------------------------------------------------------
# The policy's words (egress.spoken_secrets), compiled once per change
# ---------------------------------------------------------------------------

class SpokenPolicyError(ValueError):
    """``egress.spoken_secrets`` is missing or malformed: nothing can be read
    by it, and every caller fails closed on this."""


@dataclass(frozen=True)
class _Lexicon:
    cue_window: int
    repeat_min_digits: int
    repeat_min_word_chars: int
    max_words: Dict[str, int]
    #: cue word sequence -> (class, kind), longest first
    cues: Tuple[Tuple[Tuple[str, ...], str, str], ...]
    #: The same cues, by the word each begins with (:func:`_index`): a token
    #: is read against the cues that could begin at it, not against all.
    cue_phrases: Mapping[str, Tuple[Tuple[Tuple[str, ...], str, str], ...]]
    cue_words: Mapping[str, Tuple[str, str]]
    directions: FrozenSet[str]
    code_qualifiers: FrozenSet[str]
    benign_code_qualifiers: FrozenSet[str]
    benign_code_predicates: FrozenSet[str]
    benign_code_adverbs: FrozenSet[str]
    value_never_starts_with: FrozenSet[str]


_LEXICON: List[Any] = []                     # [raw section, compiled]: one entry


def _words_list(raw: Mapping[str, Any], key: str) -> FrozenSet[str]:
    value = raw.get(key)
    if not isinstance(value, list) or not value or not all(isinstance(w, str) and w.strip() for w in value):
        raise SpokenPolicyError(f"egress.spoken_secrets.{key} must be a non-empty list of words")
    return frozenset(w.strip().lower() for w in value)


def _count(raw: Mapping[str, Any], key: str, least: int) -> int:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise SpokenPolicyError(f"egress.spoken_secrets.{key} must be a whole number of at least {least}")
    return value


def _index(cues: Sequence[Tuple[Tuple[str, ...], str, str]]) -> Tuple[
        Dict[str, Tuple[Tuple[Tuple[str, ...], str, str], ...]], Dict[str, Tuple[str, str]]]:
    """*cues* (longest first) by the word each begins with: the cues of
    several words, in their order, and the cues of one word (the first to
    name a word is the one that word is -- as reading them in order finds).
    Built once per policy change, so reading a token costs two look-ups and
    not a pass over every cue (2026-12-03: that pass, per token, was most of
    a 9.45 s freeze of the loop the text was read on)."""
    phrases: Dict[str, List[Tuple[Tuple[str, ...], str, str]]] = {}
    alone: Dict[str, Tuple[str, str]] = {}
    for cue in cues:
        words, cls, kind = cue
        if len(words) > 1:
            phrases.setdefault(words[0], []).append(cue)
        else:
            alone.setdefault(words[0], (cls, kind))
    return {first: tuple(found) for first, found in phrases.items()}, alone


def _compile(raw: Any) -> _Lexicon:
    if not isinstance(raw, Mapping) or not raw:
        raise SpokenPolicyError("egress.spoken_secrets is not in the policy")
    classes = raw.get("classes")
    if not isinstance(classes, Mapping) or set(classes) != set(CLASSES):
        raise SpokenPolicyError(f"egress.spoken_secrets.classes must declare exactly {', '.join(CLASSES)}")
    max_words = {name: _count(classes[name] if isinstance(classes[name], Mapping) else {}, "max_words", 1)
                 for name in CLASSES}
    cues = raw.get("cues")
    if not isinstance(cues, list) or not cues:
        raise SpokenPolicyError("egress.spoken_secrets.cues must be a non-empty list")
    compiled = []
    for cue in cues:
        words = cue.get("words") if isinstance(cue, Mapping) else None
        if (not isinstance(words, list) or not words or not all(isinstance(w, str) and w.strip() for w in words)
                or cue.get("class") not in CLASSES or not isinstance(cue.get("kind"), str) or not cue["kind"]):
            raise SpokenPolicyError(f"egress.spoken_secrets.cues: {cue!r} needs words, a class and a kind")
        compiled.append((tuple(w.strip().lower() for w in words), str(cue["class"]), str(cue["kind"])))
    compiled.sort(key=lambda c: -len(c[0]))
    phrases, words_alone = _index(compiled)
    return _Lexicon(
        cue_window=_count(raw, "cue_window_words", 0),
        repeat_min_digits=_count(raw, "repeat_min_digits", 1),
        repeat_min_word_chars=_count(raw, "repeat_min_word_chars", 1),
        max_words=max_words, cues=tuple(compiled), cue_phrases=phrases, cue_words=words_alone,
        directions=_words_list(raw, "directions"),
        code_qualifiers=_words_list(raw, "code_qualifiers"),
        benign_code_qualifiers=_words_list(raw, "benign_code_qualifiers"),
        benign_code_predicates=_words_list(raw, "benign_code_predicates"),
        benign_code_adverbs=_words_list(raw, "benign_code_adverbs"),
        value_never_starts_with=_words_list(raw, "value_never_starts_with"))


def _lexicon() -> _Lexicon:
    """The policy's words, compiled -- again only when the section changed.
    RAISES :class:`SpokenPolicyError` (or the policy file's own error)."""
    from backend.core import policy_file

    raw = policy_file.section("egress").get("spoken_secrets")
    if _LEXICON and _LEXICON[0] == raw:
        return _LEXICON[1]
    compiled = _compile(raw)
    _LEXICON[:] = [raw, compiled]
    return compiled


def check_policy() -> None:
    """Raise :class:`SpokenPolicyError` (or the policy file's error) unless
    the policy's words can be read. For a caller about to REWRITE what is
    kept: a text that cannot be read is dropped, and over a whole store or a
    log folder that would empty every row -- such a caller checks first and
    leaves what it holds as it is."""
    _lexicon()


def cue_window_words() -> int:
    """Words that may stand between a cue and the value it names (policy)."""
    return _lexicon().cue_window


def spoken_value_words() -> int:
    """Words of a spoken password or passphrase, at most (policy)."""
    return _lexicon().max_words[PASSWORD_CLASS]


# ---------------------------------------------------------------------------
# The inspection view: tokens, then runs of digits
# ---------------------------------------------------------------------------

_TOKEN = re.compile(r"[A-Za-z0-9]+(?:'[A-Za-z]+)?|\S")

_UNITS = {"zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
          "six": "6", "seven": "7", "eight": "8", "nine": "9"}
_TEENS = {"ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14",
          "fifteen": "15", "sixteen": "16", "seventeen": "17", "eighteen": "18", "nineteen": "19"}
_TENS = {"twenty": "2", "thirty": "3", "forty": "4", "fourty": "4", "fifty": "5", "sixty": "6",
         "seventy": "7", "eighty": "8", "ninety": "9"}
#: Words a recogniser writes for a digit that are also ordinary words: a
#: digit only BETWEEN digits ("four to nine" inside a run).
_HOMOPHONES = {"to": "2", "too": "2", "for": "4", "fore": "4", "ate": "8", "won": "1"}
#: "oh" for zero: a digit beside a digit ("oh four seven", "four oh seven").
_ZERO_WORDS = frozenset({"oh", "o"})
_REPEATS = {"double": 2, "triple": 3, "treble": 3}
_SCALES = {"hundred": "00", "thousand": "000"}


def number_words() -> frozenset:
    """Every word this view reads as part of a number ("four", "fifteen",
    "oh", "double", "hundred", and the homophones it reads only between
    digits): words of counting, never of a person."""
    return frozenset().union(_UNITS, _TEENS, _TENS, _HOMOPHONES, _ZERO_WORDS, _REPEATS, _SCALES)
#: What may stand between two digits of one number as said or written.
_JOINERS = frozenset({",", "-", "–", "—", ".", ":", "/", "dash", "hyphen", "space"})
#: Joiners of a decimal, an address, a time or a date: one number still,
#: but no part of it is a card.
_HARD_JOINERS = frozenset({".", ":", "/"})


@dataclass
class _Tok:
    text: str
    low: str
    start: int
    end: int
    opaque: bool = False          # part of a redaction marker: read as nothing


@dataclass
class _Run:
    """One number as said: its digits, and the tokens it spans."""

    digits: str
    first: int                    # index of its first token
    last: int                     # index of its last token
    #: What each token of the run contributed, in order (for sub-runs): the
    #: token's index, its digits, and whether a ``.`` ``:`` or ``/`` stood
    #: between it and the part before (a decimal, an address, a time, a date).
    parts: Tuple[Tuple[int, str, bool], ...] = ()


def _tokens(text: str) -> List[_Tok]:
    from backend.core.redaction.egress_redactor import REDACTION_MARKER

    masked = [m.span() for m in REDACTION_MARKER.finditer(text)]
    out: List[_Tok] = []
    for m in _TOKEN.finditer(text):
        inside = any(a <= m.start() < b for a, b in masked)
        out.append(_Tok(m.group(0), m.group(0).lower(), m.start(), m.end(), inside))
    return out


def _sure(tok: _Tok) -> Optional[str]:
    """The digits *tok* certainly says, or None."""
    if tok.opaque:
        return None
    if tok.text.isdigit():
        return tok.text
    return _UNITS.get(tok.low) or _TEENS.get(tok.low)


def _numberish(tok: Optional[_Tok]) -> bool:
    return tok is not None and not tok.opaque and (
        _sure(tok) is not None or tok.low in _TENS or tok.low in _REPEATS or tok.low in _ZERO_WORDS)


#: What a speaker (or a recogniser) puts between the parts of ONE cardinal:
#: "four hundred AND eighty one", "four hundred and A one thousand".
_CARDINAL_FILLERS = frozenset({"and", "a"})
#: The most filler words between two parts of one cardinal.
_CARDINAL_FILLER_MOST = 2


def _small(toks: Sequence[_Tok], at: int) -> Optional[Tuple[int, int]]:
    """A number below one hundred said at *at* -- a unit, a teen, a tens word
    with or without its unit, or one or two written digits: ``(value, tokens
    used)``. None when no such number begins there."""
    if not 0 <= at < len(toks) or toks[at].opaque:
        return None
    tok = toks[at]
    nxt = toks[at + 1] if at + 1 < len(toks) and not toks[at + 1].opaque else None
    if tok.low in _TENS:
        tens = int(_TENS[tok.low]) * 10
        if nxt is not None and _UNITS.get(nxt.low, "0") != "0":
            return tens + int(_UNITS[nxt.low]), 2
        if (nxt is not None and nxt.text == "-" and at + 2 < len(toks) and not toks[at + 2].opaque
                and _UNITS.get(toks[at + 2].low, "0") != "0"):
            return tens + int(_UNITS[toks[at + 2].low]), 3              # "forty-two"
        return tens, 1
    if tok.low in _TEENS:
        return int(_TEENS[tok.low]), 1
    if tok.low in _UNITS:
        return int(_UNITS[tok.low]), 1
    if tok.text.isdigit() and len(tok.text) <= 2:
        return int(tok.text), 1
    return None


def _after_fillers(toks: Sequence[_Tok], at: int, reader: Any) -> Optional[Tuple[int, int]]:
    """The number *reader* finds at *at*, or past at most
    ``_CARDINAL_FILLER_MOST`` filler words there: ``(value, index after
    it)``. Fillers with no number after them are not part of anything."""
    for skipped in range(_CARDINAL_FILLER_MOST + 1):
        if skipped and (at + skipped - 1 >= len(toks) or toks[at + skipped - 1].opaque
                        or toks[at + skipped - 1].low not in _CARDINAL_FILLERS):
            break
        found = reader(toks, at + skipped)
        if found is not None:
            return found[0], at + skipped + found[1]
    return None


def _hundreds(toks: Sequence[_Tok], at: int) -> Optional[Tuple[int, int, bool]]:
    """``<small> hundred [and] [<small>]`` at *at*, or a plain ``<small>``:
    ``(value, tokens used, a scale word was said)``."""
    small = _small(toks, at)
    if small is None:
        return None
    value, used = small
    after = at + used
    if after < len(toks) and not toks[after].opaque and toks[after].low == "hundred":
        value, after = value * 100, after + 1
        rest = _after_fillers(toks, after, _small)
        if rest is not None:
            value, after = value + rest[0], rest[1]
        return value, after - at, True
    return value, used, False


def _cardinal(toks: Sequence[_Tok], at: int) -> Optional[Tuple[str, int]]:
    """The cardinal said WITH A SCALE WORD at *at* -- ``[<hundreds>] thousand
    [and] [<hundreds>]`` or ``<small> hundred [and] [<small>]``: ``(its
    digits, tokens used)``. None when no scale word is said there: such a
    number is read digit by digit, pair by pair, as it always was."""
    def hundreds(toks_: Sequence[_Tok], at_: int) -> Optional[Tuple[int, int]]:
        found = _hundreds(toks_, at_)
        return None if found is None else (found[0], found[1])

    first = _hundreds(toks, at)
    if first is None:
        return None
    value, used, scaled = first
    after = at + used
    if after < len(toks) and not toks[after].opaque and toks[after].low == "thousand":
        value, after, scaled = value * 1000, after + 1, True
        rest = _after_fillers(toks, after, hundreds)
        if rest is not None:
            value, after = value + rest[0], rest[1]
    return (str(value), after - at) if scaled else None


def _runs(toks: Sequence[_Tok]) -> List[_Run]:
    runs: List[_Run] = []
    i, n = 0, len(toks)
    while i < n:
        parts: List[Tuple[int, str, bool]] = []
        hard = False
        j = i
        while j < n:
            tok = toks[j]
            nxt = toks[j + 1] if j + 1 < n else None
            said: Optional[str] = None
            used = 1
            if tok.opaque:
                break
            cardinal = _cardinal(toks, j)
            if cardinal is not None:
                said, used = cardinal                    # "four hundred and eighty one": 481, one part
            elif tok.low in _REPEATS and nxt is not None:
                digit = _sure(nxt) or ("0" if nxt.low in _ZERO_WORDS else None)
                if digit is not None:
                    said, used = digit * _REPEATS[tok.low], 2
            elif tok.low in _TENS:
                unit = _UNITS.get(nxt.low) if nxt is not None else None
                tens = _TENS[tok.low]
                if unit is not None and unit != "0":
                    said, used = tens + unit, 2
                elif nxt is not None and nxt.text == "-" and j + 2 < n and _UNITS.get(toks[j + 2].low, "0") != "0":
                    said, used = tens + _UNITS[toks[j + 2].low], 3      # "forty-two"
                else:
                    said = tens + "0"
            elif _sure(tok) is not None:
                said = _sure(tok)
            elif tok.low in _ZERO_WORDS and (parts or _numberish(nxt)):
                said = "0"
            elif tok.low in _SCALES and parts:
                said = _SCALES[tok.low]
            elif tok.low in _HOMOPHONES and parts and nxt is not None and _sure(nxt) is not None:
                said = _HOMOPHONES[tok.low]
            elif tok.low in _JOINERS and parts and _numberish_after(toks, j + 1) and not (
                    tok.text in _TERMINATORS and nxt is not None and nxt.start > tok.end):
                hard = hard or tok.text in _HARD_JOINERS
                j += 1                                   # a joiner inside the number ("4.3.9", "4, 3, 9")
                continue
            if said is None:
                break
            parts.append((j + used - 1, said, hard))
            hard = False
            j += used
        if parts:                                        # a run begins at the token its scan began at
            runs.append(_Run("".join(d for _, d, _h in parts), i, parts[-1][0], tuple(parts)))
            i = parts[-1][0] + 1
        else:
            i += 1
    return runs


def _numberish_after(toks: Sequence[_Tok], at: int) -> bool:
    """Does a number go on at *at* (past any further joiners)?"""
    while at < len(toks) and toks[at].low in _JOINERS:
        at += 1
    if at >= len(toks):
        return False
    tok = toks[at]
    return _numberish(tok) or (tok.low in _HOMOPHONES and at + 1 < len(toks) and _sure(toks[at + 1]) is not None)


# ---------------------------------------------------------------------------
# Tier 1: a payment card, wherever it is said
# ---------------------------------------------------------------------------

_CARD_LENGTHS = range(13, 20)
_CARD_MII = frozenset("23456")            # ISO/IEC 7812-1: the identifiers bank cards carry


def _luhn(digits: str) -> bool:
    total = 0
    for index, ch in enumerate(reversed(digits)):
        d = ord(ch) - 48
        if index % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _is_card(digits: str) -> bool:
    return len(digits) in _CARD_LENGTHS and digits[0] in _CARD_MII and _luhn(digits)


def _card_written(lengths: Sequence[int]) -> bool:
    """Is this how a card number is written or read out? Unbroken; one digit
    at a time; in fours (the last group may be shorter); or 4-6-5 / 4-6-4
    (the fifteen- and fourteen-digit cards)."""
    if len(lengths) == 1 or all(n == 1 for n in lengths):
        return True
    if tuple(lengths) in ((4, 6, 5), (4, 6, 4)):
        return True
    return all(n == 4 for n in lengths[:-1]) and 1 <= lengths[-1] <= 4


def _card_in(run: _Run) -> Optional[Tuple[int, int, str]]:
    """The tokens of *run* (first, last) that say a card number, and its
    digits -- the whole run, or the longest stretch of whole tokens inside
    it (a card read out with its expiry straight after is one longer run)."""
    parts = run.parts
    best: Optional[Tuple[int, int, int, str]] = None
    for a in range(len(parts)):
        if parts[a][2]:
            continue                                     # the fraction of a decimal, the port of an address
        digits, lengths = "", []
        for b in range(a, len(parts)):
            digits += parts[b][1]
            lengths.append(len(parts[b][1]))
            if len(digits) > _CARD_LENGTHS[-1]:
                break
            # (Inside it, the groups decide: fours written with dots are a card.)
            alone = b + 1 >= len(parts) or not parts[b + 1][2]
            if alone and _is_card(digits) and _card_written(lengths) and (best is None or len(digits) > best[0]):
                first = run.first if a == 0 else parts[a - 1][0] + 1
                best = (len(digits), first, parts[b][0], digits)
    return (best[1], best[2], best[3]) if best else None


# ---------------------------------------------------------------------------
# Tier 2: what the speaker called it
# ---------------------------------------------------------------------------

#: What a speaker says before the code they are about to give: "enter test
#: code 4815", "type the lobby code".
_ENTRY_VERBS = frozenset({"enter", "entered", "entering", "type", "typed", "typing", "use", "used", "using",
                          "input", "try", "tried"})
#: Words that leave ``code`` / ``pin`` unqualified: the speaker's own.
_DETERMINERS = frozenset({"my", "the", "your", "our", "his", "her", "their", "this", "that", "a", "an",
                          "new", "old", "current", "temporary"})
#: Words a speaker corrects a number with: a run joined to the one before it
#: by these alone is the same number said again.
_CORRECTIONS = frozenset({"wait", "no", "nope", "sorry", "actually", "i", "mean", "uh", "um", "er", "erm",
                          "scratch", "that", "correction", "rather", "not", "oops", "hold", "on", "it's",
                          "its", "is", "it", "make", "let", "me", "start", "over", "again", "then", "and"})
_COPULAS = frozenset({"is", "was", "equals", ":", "="})
#: What may stand between a cue and its number with no "is": "PIN number 4391".
_ADJACENT = frozenset({"number", "numbers", "no", "#"})
#: An "is" as it is said when the number comes first: "439182, that's my code".
_BACK_LINKS = _COPULAS | frozenset({"that's", "thats", "it's", "its"})
_SET_VERBS = frozenset({"change", "changed", "changing", "set", "setting", "update", "updated", "reset",
                        "make", "made", "switch", "switched"})
_TERMINATORS = frozenset({".", "!", "?"})

#: What each cue-anchored kind needs of a number to be one: its fewest digits.
#: (A longer run under the cue still goes: recognisers join what was said.)
_MIN_DIGITS: Dict[str, int] = {CODE: 4, CVV: 3, SSN: 4, BANK: 6, CARD_SAID: 12}


def _framed(toks: Sequence[_Tok], at: int, text: str) -> bool:
    """Is the word at *at* (the one before "code") framed as a code of the
    speaker's own, or one to enter? The word before it is a determiner or a
    possessive ("my", "the", "The operator's"), or a verb of entering it -- in the
    same line."""
    if at < 1 or toks[at - 1].opaque or "\n" in text[toks[at - 1].end:toks[at].start]:
        return False
    before = toks[at - 1].low
    return before in _DETERMINERS or before in _ENTRY_VERBS or before.endswith("'s")


def _word(toks: Sequence[_Tok], at: int) -> str:
    return toks[at].low if 0 <= at < len(toks) and not toks[at].opaque else ""


def _is_word(tok: _Tok) -> bool:
    return not tok.opaque and tok.text[0].isalnum()


@dataclass(frozen=True)
class _Cue:
    """A cue: its tokens, the kind of secret it names, the class its value is
    read by (None: digits only), and whether it is the BARE "code" ("the
    code", "my code") whose software predicates are not secrets."""

    first: int
    last: int
    kind: str
    cls: Optional[str] = None
    bare: bool = False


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
        # Only a cue that begins with this word can begin here; the longest first.
        for words, cls, kind in lex.cue_phrases.get(low, ()):
            end = i + len(words) - 1
            if end >= len(toks) or any(toks[i + k].opaque for k in range(1, len(words))):
                continue
            last = toks[end].low
            if last.endswith("'s"):
                last = last[:-2]
            if last == words[-1] and all(toks[i + k].low == words[k] for k in range(1, len(words) - 1)):
                found.append(_Cue(i, end, kind, cls))
                break
        else:
            named = lex.cue_words.get(low[:-2] if low.endswith("'s") else low)
            if named is not None:
                found.append(_Cue(i, i, named[1], named[0]))
    return found


def _ends_sentence(toks: Sequence[_Tok], at: int, text: str) -> bool:
    """Is token *at* the end of a sentence? (A ``.`` ``!`` ``?`` followed by
    space or the end -- not the one inside ``Blue!42`` -- or a line break
    before the next token.)"""
    tok = toks[at]
    after = text[tok.end:toks[at + 1].start] if at + 1 < len(toks) else " "
    if "\n" in after:
        return True
    return tok.text in _TERMINATORS and (after != "" or at + 1 >= len(toks))


#: The most homophones read as digits on one side of a number.
_BRIDGE_MOST = 2


def _sounds_like_a_digit(tok: _Tok) -> Optional[str]:
    """The digit *tok* is how a recogniser writes, or None."""
    if tok.opaque:
        return None
    if tok.low in _HOMOPHONES:
        return _HOMOPHONES[tok.low]
    return "0" if tok.low in _ZERO_WORDS else None


def _bridge(toks: Sequence[_Tok], run: _Run, text: str, floor: int) -> _Run:
    """*run*, named by a cue, with the homophones that stand directly against
    it read as its digits: up to ``_BRIDGE_MOST`` before its first token
    (not reaching back past token *floor*, the cue's own end), and after its
    last only when the sentence ends with them."""
    lead: List[Tuple[int, str, bool]] = []
    at = run.first - 1
    while at > floor and len(lead) < _BRIDGE_MOST and _sounds_like_a_digit(toks[at]) is not None \
            and not _ends_sentence(toks, at, text):
        lead.insert(0, (at, _sounds_like_a_digit(toks[at]) or "", False))
        at -= 1
    tail: List[Tuple[int, str, bool]] = []
    at = run.last + 1
    while at < len(toks) and len(tail) < _BRIDGE_MOST and _sounds_like_a_digit(toks[at]) is not None:
        tail.append((at, _sounds_like_a_digit(toks[at]) or "", False))
        at += 1
    # After the number, only when nothing but the sentence's end follows:
    # "4391 for the door" keeps its "for".
    if tail and not all(not _is_word(tok) for tok in toks[at:at + 1]) and not _ends_sentence(toks, at - 1, text):
        tail = []
    if not lead and not tail:
        return run
    parts = tuple(lead) + run.parts + tuple(tail)
    return _Run("".join(d for _, d, _h in parts), lead[0][0] if lead else run.first,
                tail[-1][0] if tail else run.last, parts)


def _number_spans(toks: Sequence[_Tok], runs: Sequence[_Run], cue: _Cue, text: str,
                  lex: _Lexicon) -> List[Tuple[int, int, str]]:
    """Token ranges (and digits) of the runs *cue* names: the one its
    sentence links it to (straight after it, after its "is", or before it
    across an "is"), within the window -- and every run chained to that one
    by correction words alone -- each with the homophones standing against
    it (:func:`_bridge`). Nothing unless one of them is long enough to be
    what the cue says."""
    first, last, kind = cue.first, cue.last, cue.kind
    window = lex.cue_window
    by_first = {run.first: run for run in runs}
    by_last = {run.last: run for run in runs}

    def named_after() -> Optional[_Run]:
        words, linked, others = 0, False, False
        at = last + 1
        while at < len(toks):
            if _ends_sentence(toks, at - 1, text):
                return None
            run = by_first.get(at)
            if run is not None:
                return run if linked or not others else None
            tok = toks[at]
            if tok.opaque:
                return None
            if tok.low in _COPULAS:
                if not tok.text[0].isalnum() and others:
                    return None                          # the colon of some later field, not this cue's
                linked = True
            elif _is_word(tok):
                # A word that sounds like a digit does not part a cue from its
                # number ("is for eight one five nine"): whether it IS one of
                # the number's digits is decided where the number is found
                # (:func:`_bridge`) -- only when it stands directly against it.
                if (tok.low not in _CORRECTIONS and tok.low not in _ADJACENT
                        and _sounds_like_a_digit(tok) is None):
                    if linked:
                        return None                      # "the code is on the fridge ..."
                    others = True
                words += 1
                if words > window:
                    return None
            at += 1
        return None

    def named_before() -> Optional[_Run]:
        # "<number> is my verification code": between the "is" and the cue
        # stand only the words that belong to the cue's own name.
        naming = _DETERMINERS | lex.code_qualifiers | _ADJACENT
        words, linked = 0, False
        at = first - 1
        while at >= 0:
            run = by_last.get(at)
            if run is not None:
                return run if linked else None
            tok = toks[at]
            if tok.opaque or _ends_sentence(toks, at, text):
                return None
            if tok.low in _BACK_LINKS:
                linked = True
            elif _is_word(tok):
                if linked and tok.low not in _CORRECTIONS:
                    return None
                if not linked and tok.low not in naming:
                    return None                          # "2024 was the year I changed my PIN"
                words += 1
                if words > window:
                    return None
            at -= 1
        return None

    def corrected(from_run: _Run, step: int) -> Optional[_Run]:
        """The run joined to *from_run* by correction words alone, if any
        (a sentence's end does not part a correction from what it corrects)."""
        at = from_run.last + 1 if step > 0 else from_run.first - 1
        words = 0
        while 0 <= at < len(toks):
            run = by_first.get(at) if step > 0 else by_last.get(at)
            if run is not None:
                return run
            tok = toks[at]
            if tok.opaque:
                return None
            if _is_word(tok):
                if tok.low not in _CORRECTIONS:
                    return None
                words += 1
                if words > window:
                    return None
            at += step
        return None

    chain: List[_Run] = []
    head, step = named_after(), 1
    if head is None:
        head, step = named_before(), -1
    while head is not None:
        chain.append(head)
        head = corrected(head, step)
    # Never back past the cue itself (a number after it), nor past the text's start.
    floor = last if step > 0 else -1
    chain = [_bridge(toks, run, text, floor) for run in chain]
    if not any(len(run.digits) >= _MIN_DIGITS.get(kind, _MIN_DIGITS[CODE]) for run in chain):
        return []
    return [(run.first, run.last, run.digits) for run in chain]


def _value_start(toks: Sequence[_Tok], cue: _Cue, text: str, lex: _Lexicon) -> Optional[int]:
    """The token a cue's value begins at: after its "is" / ":" / "=" (or
    "to", when the sentence sets or changes it), after a possessive ("the
    password's hunter2"), or straight after the cue when a verb of entering
    stands before it ("enter the code Maple Leaf"). None when nothing links."""
    first, last = cue.first, cue.last
    window = lex.cue_window
    before = range(max(0, first - window - 1), first)
    setting = any(toks[k].low in _SET_VERBS for k in before)
    if toks[last].low.endswith("'s"):
        return last + 1
    if cue.cls in (COMPACT, PASSWORD_CLASS) and any(toks[k].low in _ENTRY_VERBS for k in before) \
            and last + 1 < len(toks) and _is_word(toks[last + 1]) and toks[last + 1].low not in _COPULAS \
            and toks[last + 1].low not in lex.value_never_starts_with:
        return last + 1
    at, words = last + 1, 0
    while at < len(toks):
        tok = toks[at]
        if tok.low in _COPULAS or (setting and tok.low == "to"):
            if not tok.text[0].isalnum() and words:
                return None                              # the colon of some later field, not this cue's
            return at + 1
        if _ends_sentence(toks, at, text):
            return None
        if _is_word(tok):
            words += 1
            if words > window:
                return None
        at += 1
    return None


def _software(toks: Sequence[_Tok], at: int, lex: _Lexicon) -> bool:
    """Does what follows a BARE "the code is" say what software is or where it
    is ("broken", "still failing", "in main.py")?"""
    while at < len(toks) and toks[at].low in lex.benign_code_adverbs:
        at += 1
    return at < len(toks) and toks[at].low in lex.benign_code_predicates


def _value_span(toks: Sequence[_Tok], cue: _Cue, text: str, lex: _Lexicon) -> Optional[Tuple[int, int]]:
    """Token range of the value *cue* names, read by its class: after it, or
    -- a compact secret or an answer -- before it across an "is". None when
    there is none (or only what is already redacted)."""
    found = _value_after(toks, cue, text, lex)
    after = found is not None
    if found is None and cue.cls in (COMPACT, SHORT_ANSWER):
        found = _value_before(toks, cue, text, lex)
    if found is None:
        return None
    # The cue's value already taken -- a redaction where it stands ("my code
    # is [REDACTED], type it in"): what comes after it is not the secret.
    step = 1 if after else -1
    at = found[0] if after else found[1]
    while found[0] <= at <= found[1] and not toks[at].opaque and not _is_word(toks[at]):
        at += step
    if found[0] <= at <= found[1] and toks[at].opaque:
        return None
    value_from, value_to = found
    # Its ends are words: not the sentence's full stop, a comma after the cue,
    # or a redaction already made (a marker is never cut into).
    while value_to >= value_from and not _is_word(toks[value_to]):
        value_to -= 1
    while value_from <= value_to and not _is_word(toks[value_from]):
        value_from += 1
    if value_to < value_from:
        return None
    if all(tok.opaque or not _is_word(tok) or tok.low in _CORRECTIONS for tok in toks[value_from:value_to + 1]):
        return None                                      # already redacted, and "wait, sorry": nothing new
    return value_from, value_to


def _value_after(toks: Sequence[_Tok], cue: _Cue, text: str, lex: _Lexicon) -> Optional[Tuple[int, int]]:
    value_from = _value_start(toks, cue, text, lex)
    if value_from is None or value_from >= len(toks):
        return None
    if cue.bare and _software(toks, value_from, lex):
        return None                                      # "the code is broken": software, not a secret
    if cue.cls == COMPACT and toks[value_from].text.isdigit():
        return None                                      # written as a number: judged as one (_number_spans)
    limit = lex.max_words[cue.cls or COMPACT]
    end, said = value_from, 0
    if cue.cls == DIRECTIONAL:
        # Numbers and the directions between them, nothing else.
        digits = False
        while end < len(toks):
            tok = toks[end]
            if _numberish(tok) or tok.text.isdigit():
                digits = True
            elif tok.low not in lex.directions and tok.text not in (",", "-"):
                break
            if _is_word(tok):
                said += 1
                if said > limit:
                    break
            end += 1
        return (value_from, end - 1) if digits and end > value_from else None
    while end < len(toks):
        if _is_word(toks[end]) or toks[end].opaque:
            said += 1
            if said > limit:
                break
        if cue.cls == MNEMONIC:
            # Every word of the phrase, across commas and pauses -- up to a line break.
            if end + 1 < len(toks) and "\n" in text[toks[end].end:toks[end + 1].start]:
                end += 1
                break
        elif _ends_sentence(toks, end, text):
            end += 1
            break
        end += 1
    return value_from, end - 1


def _value_before(toks: Sequence[_Tok], cue: _Cue, text: str, lex: _Lexicon) -> Optional[Tuple[int, int]]:
    """"Blue Harbor is my door code": between the "is" and the cue stand only
    the words of the cue's own name; the value is the words before the "is",
    back to the sentence's start, bounded by the class."""
    naming = _DETERMINERS | lex.code_qualifiers | _ADJACENT
    at = cue.first - 1
    while at >= 0 and _is_word(toks[at]) and toks[at].low not in _BACK_LINKS \
            and (toks[at].low in naming or toks[at].low.endswith("'s")):
        at -= 1
    if at < 0 or toks[at].low not in _BACK_LINKS:
        return None
    value_to = at - 1
    start, said = value_to, 0
    limit = lex.max_words[cue.cls or COMPACT]
    while start >= 0 and not toks[start].opaque:
        if start < value_to and _ends_sentence(toks, start, text):
            break
        if _is_word(toks[start]):
            said += 1
            if said > limit:
                break
        start -= 1
    value_from = start + 1
    return (value_from, value_to) if value_to >= value_from else None


# ---------------------------------------------------------------------------
# The findings
# ---------------------------------------------------------------------------

def _findings(toks: Sequence[_Tok], runs: Sequence[_Run], text: str) -> List[Tuple[int, int, str, str]]:
    """Every secret the text itself names: ``(first token, last token, kind,
    value)`` -- *value* its digits, or a password's words as said."""
    found: List[Tuple[int, int, str, str]] = []
    for run in runs:
        card = _card_in(run)
        if card is not None:
            found.append((card[0], card[1], CARD, card[2]))
    lex = _lexicon()
    for cue in _cues(toks, text, lex):
        numbers: List[Tuple[int, int, str]] = []
        if cue.cls in (None, COMPACT):
            numbers = _number_spans(toks, runs, cue, text, lex)
            found.extend((a, b, cue.kind, digits) for a, b, digits in numbers)
        if numbers or cue.cls is None:
            continue
        value = _value_span(toks, cue, text, lex)
        if value is not None:
            said = text[toks[value[0]].start:toks[value[1]].end]
            found.append((value[0], value[1], cue.kind, said))
    return found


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
        # Only an ending SHORTER than the longest known number can be the
        # beginning of one, so only those are put together: every ending of
        # a long number, each joined whole, was the square of its length
        # (2026-12-03: 18.9 s for 64 000 characters of digits).
        left = sum(len(d) for _at, d, _hard in parts)
        for a in range(len(parts)):
            if left < 2:
                break
            if left < longest:
                tail = "".join(d for _at, d, _hard in parts[a:])
                if any(k.startswith(tail) and k != tail for k in digits):
                    found.append((runs[-1].first if a == 0 else parts[a - 1][0] + 1, runs[-1].last, REPEAT))
                    break
            left -= len(parts[a][1])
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


def _read(text: str) -> Tuple[List[_Tok], List[_Run]]:
    toks = _tokens(text)
    return toks, _runs(toks)


def spans(text: str, known: FrozenSet[str] = frozenset()) -> List[Span]:
    """Every spoken secret in *text*, as spans of *text*: sorted, not
    overlapping. *known*: secrets other texts of the same exchange named
    (:func:`values`), found here wherever they are said again. (The
    redactor that calls this fails closed on any fault.)"""
    if not isinstance(text, str) or not text.strip():
        return []
    toks, runs = _read(text)
    if not toks:
        return []
    ranges = [(a, b, kind) for a, b, kind, _value in _findings(toks, runs, text)]
    if known:
        ranges.extend(_repeats(toks, runs, text, known))
    found = sorted((toks[a].start, toks[b].end, kind) for a, b, kind in ranges)
    merged: List[Span] = []
    for start, end, kind in found:
        if merged and start < merged[-1].end:
            if end > merged[-1].end:
                merged[-1] = Span(merged[-1].start, end, merged[-1].kind)
            continue
        merged.append(Span(start, end, kind))
    return merged


def _normal(value: str) -> str:
    """A value as it is looked for again: its words, lower case, joined by
    single spaces (a hyphen or underscore between them is a space)."""
    return " ".join(re.sub(r"[-_]+", " ", value).lower().split())


def values(text: str) -> FrozenSet[str]:
    """The secrets *text* names, as they are looked for elsewhere: a
    number's digits; a value's words, normalised (:func:`_normal`), and the
    digits any number said in them comes to. Held in memory only, for the
    reading of the same exchange's other texts -- never kept."""
    if not isinstance(text, str) or not text.strip():
        return frozenset()
    lex = _lexicon()
    toks, runs = _read(text)
    found = set()
    for _a, _b, _kind, value in _findings(toks, runs, text):
        if value.isdigit():
            if len(value) >= lex.repeat_min_digits:
                found.add(value)
            continue
        words = _normal(value)
        if len(words) >= lex.repeat_min_word_chars:
            found.add(words)
        for run in _runs(_tokens(value)):
            if len(run.digits) >= lex.repeat_min_digits:
                found.add(run.digits)
    return frozenset(found)


def digit_view(text: str) -> List[Tuple[str, int, int]]:
    """The inspection view of *text*: each number as said -- ``(digits,
    start, end)`` in the original text. For tests and diagnostics."""
    toks = _tokens(text or "")
    return [(run.digits, toks[run.first].start, toks[run.last].end) for run in _runs(toks)]


__all__ = ["ANSWER", "BANK", "CARD", "CARD_SAID", "CLASSES", "CODE", "COMBINATION", "CVV", "PASSWORD", "RECOVERY",
           "REPEAT", "RULES_VERSION", "SSN", "Span", "SpokenPolicyError", "check_policy", "cue_window_words", "digit_view", "spans",
           "number_words", "spoken_value_words", "values"]
