"""
spoken_numbers - whether a number a step acts on is one the user SAID.

WHY
---
2026-11-24 22:03: "open a calculator and work out a hundred and twenty eight
times" -- and the rest, "four six", came as a turn of its own. The planner
wrote "multiply 128 by 7 (the user said 'a hundred and twenty eight times'
and the amount to multiply by was cut off -- 7 is what was understood)",
and Calculator was driven to 896. The planner KNEW the number was missing,
and filled it in. Nothing checked a number a step acts on against what the
user said, as ``spoken_names`` checks a name.

WHAT
----
* :func:`said_in` -- every number in the user's words: digits, and numbers
  said in words ("a hundred and twenty eight", "two thousand twenty four",
  "three point five", "third", "double", "fifteen percent"), and digits said
  one by one as the number they spell ("four six" is 4, 6 and 46). The words
  are language data (``backend/config/spoken_numbers.json``), not code.
* :func:`numerals_in` -- the numbers a step's text carries, as digits.
* :func:`unsaid_in_step` -- the question to ask before a planned step acts
  on a number the user never said (nor said earlier in the conversation, nor
  is shown on their desktop by name): "" when every number is theirs. The
  plan audit asks it (``agentic_safety_gate._resolve_quantities``), and a
  step it holds is not run -- the user is asked, and their answer plans it.

WHERE A NUMBER CAME FROM
------------------------
A number in a step is the user's when they SAID it: in this command, or in
an earlier turn of theirs. It may also have been SEEN: named on a display
(a window's title -- on the user's screens or JARVIS's own; *observed*: what
JARVIS read off a screen, when a caller has it). JARVIS's own earlier words
are NOT seen: what it said may be what it guessed. A seen number is not made
up, but the page or window that showed it is not the user: a title reading
"transfer 5000" must never set an amount.

A seen window title QUOTED in a step is a reference to that window, not a
quantity: "type 42 into Untitled 2" acts on 42, and names the window
"Untitled 2". Its numbers are not the step's (unless the step's effect asks
the user first: then nothing is set aside). Any other occurrence of the same
number in the step is still a quantity. So a seen number counts only for a step whose
effect (``intent_audit``) the policy opens to it
(``spoken_numbers.observed_numbers_for``: reads, by default) -- and never for
an effect that asks the user first (``intent_audit.confirm_effects``), nor
for one that could not be judged, whatever the policy says. 2026-11-30:
"look at the video and tell me what's happening" was refused because the
video's title said "November 29, 2026", and the user had not.

Only the arguments an action DECLARES carry the user's quantities are read
(``ActionContract.quantities``: ``operate_app``'s instruction). Every other
number is the action's own -- a shell command's options, a time computed
from "tomorrow at three", a read limit -- and is never asked about; a name is
``spoken_names``'s to check.
"""
from __future__ import annotations

import json
import logging
import os
import re
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Set

logger = logging.getLogger(__name__)

_DATA = Path(__file__).resolve().parents[1] / "config" / "spoken_numbers.json"
_KEYS = ("units", "teens", "tens", "scales", "articles", "joiners", "point", "ordinals", "multiples", "percent")
#: A number written in digits, standing alone (not part of a word or a name
#: like "v2" or "1Password"): thousands separated by commas, a decimal part.
_NUMERAL = re.compile(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(?![\w])")


def data_path() -> Path:
    """The language data (``JARVIS_SPOKEN_NUMBERS_PATH``, else the repo's)."""
    return Path(os.environ.get("JARVIS_SPOKEN_NUMBERS_PATH") or _DATA)


@lru_cache(maxsize=4)
def _table_of(path: str, mtime: float) -> Dict[str, Any]:
    found = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _KEYS if k not in found]
    if missing:
        raise ValueError(f"{path} lacks {', '.join(missing)}")
    return found


def table() -> Dict[str, Any]:
    """How numbers are said. Raises when the data cannot be read."""
    path = data_path()
    return _table_of(str(path), path.stat().st_mtime)


def _decimal(value: Any) -> Optional[Decimal]:
    try:
        return Decimal(str(value)).normalize()
    except (InvalidOperation, ValueError):
        return None


def numerals_in(text: Any) -> List[Decimal]:
    """The numbers *text* carries in digits, in order."""
    out: List[Decimal] = []
    for whole, decimals in _NUMERAL.findall(str(text or "")):
        value = _decimal(whole.replace(",", "") + (f".{decimals}" if decimals else ""))
        if value is not None:
            out.append(value)
    return out


def _number_at(tokens: Sequence[str], i: int, t: Dict[str, Any]) -> "tuple[Optional[Decimal], int]":
    """The number said in words starting at *tokens[i]*, and where it ends;
    ``(None, i)`` when none starts there. One number: a unit after a unit, or
    tens after anything but a scale, starts the next ("four six", "seven
    thirty")."""
    units, teens, tens, scales = t["units"], t["teens"], t["tens"], t["scales"]
    word = tokens[i]
    if word in t["ordinals"]:
        return _decimal(t["ordinals"][word]), i + 1
    if word in t["multiples"]:
        return _decimal(t["multiples"][word]), i + 1
    k, total, current, seen, last = i, 0, 0, False, ""
    if word in t["articles"]:
        if i + 1 < len(tokens) and tokens[i + 1] in scales:
            k, current, seen = i + 1, 1, True           # "a hundred": one hundred
        else:
            return None, i
    while k < len(tokens):
        word = tokens[k]
        if word in units or word in teens:
            if last in ("unit", "teen") or (last == "ten" and word in teens):
                break
            current += int(units.get(word, teens.get(word)))
            last, seen = ("unit" if word in units else "teen"), True
        elif word in tens:
            if last in ("unit", "teen", "ten"):
                break
            current += int(tens[word])
            last, seen = "ten", True
        elif word in scales:
            if not seen:
                current = 1                              # "hundred" said alone
            scale = int(scales[word])
            if scale < 1000:
                current = (current or 1) * scale
            else:
                total += (current or 1) * scale
                current = 0
            last, seen = "scale", True
        elif (word in t["joiners"] and seen and k + 1 < len(tokens)
              and (tokens[k + 1] in units or tokens[k + 1] in teens or tokens[k + 1] in tens)):
            pass                                         # "a hundred AND twenty"
        elif word in t["point"] and seen and k + 1 < len(tokens) and tokens[k + 1] in units:
            digits = []
            k += 1
            while k < len(tokens) and tokens[k] in units:
                digits.append(str(units[tokens[k]]))
                k += 1
            return _decimal(f"{total + current}.{''.join(digits)}"), k
        else:
            break
        k += 1
    if not seen:
        return None, i
    return _decimal(total + current), k


def _spelled(run: Sequence[Decimal]) -> Set[Decimal]:
    """Whole numbers said one after another, as the number they spell
    ("four six": 46; "twenty twenty four": 2024)."""
    out: Set[Decimal] = set()
    whole = [v for v in run if v == v.to_integral_value() and v >= 0]
    if len(whole) != len(run):
        return out
    for start in range(len(run)):
        for end in range(start + 2, len(run) + 1):
            value = _decimal("".join(str(int(v)) for v in run[start:end]))
            if value is not None:
                out.add(value)
    return out


def said_in(words: Any) -> Set[Decimal]:
    """Every number in *words*: in digits, in words, digits said one by one
    as the number they spell, a multiple as itself and its inverse ("half":
    0.5 and 2), and a percentage as itself and its fraction. Raises when the
    language data cannot be read."""
    t = table()
    text = str(words or "")
    found: Set[Decimal] = set()
    tokens = re.findall(r"[a-z]+|\d+(?:[.,]\d+)*", text.casefold())
    multiples = {_decimal(v) for v in t["multiples"].values()}
    run: List[Decimal] = []
    i = 0
    while i < len(tokens):
        token = tokens[i]
        value: Optional[Decimal]
        if token[0].isdigit():
            value, end = _decimal(token.replace(",", "")), i + 1
        else:
            value, end = _number_at(tokens, i, t)
        if value is None:
            found |= _spelled(run)
            run = []
            i += 1
            continue
        found.add(value)
        if value in multiples and value != 0:
            found.add((Decimal(1) / value).normalize())
        if end < len(tokens) and tokens[end] in t["percent"]:
            found.add((value / Decimal(100)).normalize())
        run.append(value)
        i = end
    found |= _spelled(run)
    return found


def _quantities(contract: Any, args: Any, description: str) -> List[str]:
    """The texts of a step that carry the user's quantities: each argument
    its contract declares (``quantities``); the step's goal -- passed as its
    *description*, not among its arguments -- where :data:`GOAL` is one."""
    from backend.core.action_contract import GOAL

    given = args if isinstance(args, dict) else {}
    out: List[str] = []
    for argument in getattr(contract, "quantities", None) or ():
        value = given.get(argument)
        if value is None and argument == GOAL:
            value = description
        for item in (value if isinstance(value, (list, tuple)) else [value]):
            if isinstance(item, str) and item.strip():
                out.append(item)
    return out


def _shown(n: Decimal) -> str:
    """*n* as it is said back: 46, 3.5 -- never 4.6E+1."""
    return format(n.normalize(), "f")


def question(missing: Sequence[Decimal], words: str, *, only_seen: Sequence[Decimal] = ()) -> str:
    """What to ask about numbers the user did not say (*only_seen*: those of
    them that were shown, not said -- said so, rather than called a guess)."""
    listed = ", ".join(_shown(n) for n in missing)
    heard = " ".join(str(words or "").split())
    tail = (f' -- I heard: "{heard if len(heard) <= 160 else "..." + heard[-157:]}"' if heard else "")
    seen = [n for n in missing if n in set(only_seen)]
    why = (f"; I only read {', '.join(_shown(n) for n in seen)} on a screen, and a number on a screen never "
           "sets what I change" if seen else ", and I won't guess a number")
    return f"I didn't do that: you didn't say {listed}{why}{tail}. What number did you mean?"


def _asking_effects() -> FrozenSet[str]:
    """Effects that ask the user first (and ``unknown``): nothing in such a
    step is set aside as a reference. Unreadable: every effect asks."""
    try:
        from backend.core import intent_audit
        return intent_audit.confirm_effects() | {intent_audit.UNKNOWN, ""}
    except Exception:  # noqa: BLE001
        return frozenset({""}) | frozenset(["reads", "changes_local", "communicates", "deletes", "spends",
                                            "account_security", "unknown"])


def _without_references(text: str, titles: Sequence[str]) -> str:
    """*text* with every exact occurrence of a seen *titles* taken out
    (longest first): the window it names is a reference, not a quantity."""
    out = str(text or "")
    for title in sorted(set(titles), key=len, reverse=True):
        if numerals_in(title):
            out = out.replace(title, " ")
    return out


def observed_numbers_for() -> FrozenSet[str]:
    """The step effects a SEEN number may count for: the policy's
    ``spoken_numbers.observed_numbers_for``, less every effect that asks the
    user first and ``unknown`` -- a seen number never sets what is sent,
    deleted, spent or secured, whatever the policy says. Unreadable: none."""
    try:
        from backend.core import intent_audit, policy_file
        named = (policy_file.section("spoken_numbers") or {}).get("observed_numbers_for") or ()
        if isinstance(named, str):
            named = [named]
        chosen = {str(e).strip() for e in named} & set(intent_audit.EFFECTS)
        return frozenset(chosen - intent_audit.confirm_effects() - {intent_audit.UNKNOWN})
    except Exception:  # noqa: BLE001 -- not knowing which effects may use one: none may
        logger.debug("[SpokenNumbers] observed_numbers_for unreadable: none", exc_info=True)
        return frozenset()


def unsaid_in_step(capability: str, args: Any, *, description: str = "", words: Optional[str] = None,
                   earlier: Iterable[str] = (), shown: Iterable[str] = (), observed: Iterable[str] = (),
                   effect: str = "") -> str:
    """The question to ask before a planned step of *capability* acts on a
    number the user never said, or "". What it acts on: the arguments its
    contract declares carry the user's quantities (:func:`_quantities`; none
    declared -- or no contract -- nothing to check). Said: the command's words
    (*words*; ``command_words`` by default) and the user's *earlier* turns.
    Seen: what a display *shown* names (a window "Untitled 2") and what JARVIS
    *observed* and reported -- counted only when the step's *effect* is one
    :func:`observed_numbers_for` opens (module docstring). NEVER raises: a
    check that cannot run asks."""
    try:
        try:
            from backend.core.agent_bindings import resolve_action
            contract = resolve_action(capability).contract
        except Exception:  # noqa: BLE001 -- no contract: no declared quantities
            logger.debug("[SpokenNumbers] no contract for %r", capability)
            return ""
        acted = _quantities(contract, args, description)
        shown = [str(t) for t in shown if str(t or "").strip()]
        if effect not in _asking_effects():
            acted = [_without_references(text, shown) for text in acted]
        numbers = [n for text in acted for n in numerals_in(text)]
        if not numbers:
            return ""
        if words is None:
            from backend.core.command_identity import command_words
            words = command_words.get() or ""
        said = said_in(words)
        for text in earlier:
            said |= said_in(text)
        seen: Set[Decimal] = set()
        for text in list(shown) + list(observed):
            seen |= said_in(text)
        counted = said | (seen if effect in observed_numbers_for() else set())
        missing = list(dict.fromkeys(n for n in numbers if n not in counted))
        if not missing:
            return ""
        only_seen = [n for n in missing if n in seen]
        logger.info("[SpokenNumbers] %s (%s) would act on %s, which the user did not say%s: asking", capability,
                    effect or "effect unknown", ", ".join(_shown(n) for n in missing),
                    f" ({', '.join(_shown(n) for n in only_seen)} only seen)" if only_seen else "")
        return question(missing, words, only_seen=only_seen)
    except Exception as exc:  # noqa: BLE001 -- a check that cannot run does not stand in for the user
        logger.warning("[SpokenNumbers] %s not checked (%s): asking", capability, exc)
        return "I didn't do that: I couldn't check the numbers in it against what you said. Say it again."


__all__ = ["data_path", "numerals_in", "observed_numbers_for", "question", "said_in", "table", "unsaid_in_step"]
