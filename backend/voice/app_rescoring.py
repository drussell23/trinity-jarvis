"""
app_rescoring - an app's name the recogniser was unsure of, said where a command names an app.

WHY
---
2026-11-30 (live): "move the Finder window to your display" came out as
"finest", "finance" and "binder". Biasing the recogniser toward "finder" in
every sentence is what puts app names into ordinary speech
(``asr_bias_tiers``): a common-word app name is left out of the bias list
unless its app is in front. So it is recovered AFTER recognition, only where
a command names an app, and only when the recogniser itself was unsure.

WHAT
----
:func:`apply` reads a turn's words with their confidences
(``backend.voice.recognition``). A word is read as an app's name when ALL hold:

* the recogniser was unsure of it: its confidence is at most the policy's
  ``asr_bias.rescoring.max_confidence``;
* it stands within ``window_words`` of an ANCHOR -- a word of the name of an
  action whose contract takes one of the policy's ``arguments`` (an app):
  "move" of ``move_window``, "open" of ``open_app``, "window", "app". The
  anchors are read from the live contracts (``agent_bindings``); none is
  written here, and function words are never anchors;
* it is not an anchor, a function word or an app's name already;
* ONE installed or running app sounds like it (``spoken_names.alike``, or
  the recogniser's own runner-up for the word names the app outright): at
  least ``min_alike``, and ``min_margin`` above the next app.

"move finest to your display" becomes "move finder to your display";
"that's the finest finance report" has no anchor beside it and is left
alone. What was heard is kept beside the word as its first alternative, and
every change is recorded on the turn (``rescored``) and logged.

Only single-word names are recovered (a name of several words is biased as
a phrase instead). NEVER raises: a turn that cannot be read is returned as
it came.
"""
from __future__ import annotations

import logging
import math
from functools import lru_cache
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.AppRescoring")

_said: set = set()


def policy() -> Dict[str, Any]:
    """``asr_bias.rescoring``, validated; raises when it does not hold."""
    from backend.core import policy_file
    found = dict((policy_file.section("asr_bias") or {})["rescoring"])

    def unit(key: str) -> float:
        value = found[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
            raise ValueError(f"rescoring.{key} must be between 0 and 1")
        return float(value)
    window = found["window_words"]
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise ValueError("rescoring.window_words must be a whole number of at least 1")
    arguments = [str(a) for a in found["arguments"]]
    if not arguments:
        raise ValueError("rescoring.arguments must name an argument")
    letters = found["min_anchor_letters"]
    if isinstance(letters, bool) or not isinstance(letters, int) or letters < 1:
        raise ValueError("rescoring.min_anchor_letters must be a whole number of at least 1")
    return {"max_confidence": unit("max_confidence"), "min_alike": unit("min_alike"),
            "min_margin": unit("min_margin"), "window_words": window, "arguments": frozenset(arguments),
            "min_anchor_letters": letters}


def _policy_or_none() -> Optional[Dict[str, Any]]:
    try:
        return policy()
    except Exception as exc:  # noqa: BLE001
        why = f"{type(exc).__name__}: {exc}"
        if why not in _said:
            _said.add(why)
            logger.warning("[AppRescoring] asr_bias.rescoring does not hold (%s): no word is rescored", why)
        return None


@lru_cache(maxsize=8)
def _anchors_of(capabilities: Tuple[Tuple[str, Tuple[str, ...]], ...], arguments: FrozenSet[str],
                function: FrozenSet[str], least: int) -> FrozenSet[str]:
    out = set()
    for name, takes in capabilities:
        if arguments & set(takes):
            out.update(w for w in name.lower().split("_") if len(w) >= least and w not in function)
    return frozenset(out)


def anchors(arguments: FrozenSet[str], least: int = 1) -> FrozenSet[str]:
    """The words a command that names an app is declared with: the words of
    every action's name whose contract takes one of *arguments*, of at least
    *least* letters, less the function words. Read from the live contracts.
    Blocking the first time."""
    from backend.core.spoken_names import function_words
    return _anchors_of(tuple((name, takes) for name, takes, _summary in declared_actions()), arguments,
                       frozenset(function_words()), int(least))


def declared_actions() -> Tuple[Tuple[str, Tuple[str, ...], str], ...]:
    """Every action JARVIS declares now: ``(its name, the arguments its
    contract takes, its summary)``, by name. The one reading of the live
    contracts for what is SAID about them (the anchors here; the calibration
    prompts, ``calibration_prompts``). Blocking the first time."""
    from backend.core.agent_bindings import get_agent_bindings, resolve_action

    declared: Dict[str, Tuple[str, Tuple[str, ...], str]] = {}
    for binding in get_agent_bindings().values():
        for capability in binding.capabilities:
            try:
                contract = resolve_action(capability).contract
            except Exception:  # noqa: BLE001 -- an action that cannot be read says nothing
                continue
            if contract is None:
                continue
            takes = tuple(sorted({*(getattr(contract, "requires", None) or {}),
                                  *(getattr(contract, "optional", None) or {})}))
            declared[str(capability)] = (str(capability), takes, str(getattr(contract, "summary", "") or ""))
    return tuple(declared[name] for name in sorted(declared))


def _plain(word: str) -> str:
    from backend.voice.asr_context import normalize_phrase
    return normalize_phrase(word)


def app_names() -> List[str]:
    """The single-word names an app is said by now: the recogniser's whole
    vocabulary of running and installed apps and their aliases
    (``asr_context.current_phrases`` -- every tier of it)."""
    from backend.voice.asr_context import current_phrases
    return [p for p in current_phrases() if " " not in p]


def _best(heard: str, alternatives: Iterable[str], names: Sequence[str]) -> Tuple[str, float, float]:
    """``(the app it sounds most like, how alike, how alike the next is)``."""
    from backend.core.spoken_names import alike

    offered = {_plain(a) for a in alternatives}
    scored = sorted(((1.0 if n in offered else alike(heard, n), n) for n in names), reverse=True)
    if not scored:
        return "", 0.0, 0.0
    return scored[0][1], scored[0][0], scored[1][0] if len(scored) > 1 else 0.0


def rescored(words: Sequence[Any], *, names: Sequence[str], anchor_words: FrozenSet[str],
             function: FrozenSet[str], found: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The changes for *words* (``recognition.Word``): ``[{index, heard, as,
    anchor, confidence, alike}]``. Pure."""
    plain = [_plain(getattr(w, "text", "")) for w in words]
    known = set(names)
    out: List[Dict[str, Any]] = []
    for i, word in enumerate(words):
        heard = plain[i]
        confidence = float(getattr(word, "confidence", 1.0))
        if (not heard or " " in heard or confidence > found["max_confidence"] or heard in known
                or heard in anchor_words or heard in function):
            continue
        near = [plain[j] for j in range(max(0, i - found["window_words"]), min(len(words), i + found["window_words"] + 1))
                if j != i and plain[j] in anchor_words]
        if not near:
            continue
        app, score, runner_up = _best(heard, (a.text for a in getattr(word, "alternatives", ()) or ()), names)
        if not app or score < found["min_alike"] or score - runner_up < found["min_margin"]:
            continue
        out.append({"index": i, "heard": heard, "as": app, "anchor": near[0], "confidence": round(confidence, 3),
                    "alike": round(score, 3)})
    return out


def apply(payload: Any, *, names: Optional[Callable[[], Sequence[str]]] = None,
          anchor_words: Optional[Callable[[FrozenSet[str]], FrozenSet[str]]] = None) -> Any:
    """*payload* (a ``turn_end``) with every such word read as its app: the
    text, the recognition's word (what was heard kept as its first
    alternative) and a ``rescored`` record. Unchanged when nothing is; the
    payload given is never modified. NEVER raises."""
    try:
        from backend.voice import recognition
        heard = recognition.parse(payload)
        found = _policy_or_none()
        if heard is None or found is None or not heard.words:
            return payload
        text = str(payload.get("text") or "")
        tokens = text.split()
        if len(tokens) != len(heard.words):
            return payload                              # the words do not line up with the text: nothing is guessed
        apps = list((names or app_names)())
        from backend.core.spoken_names import function_words
        changes = rescored(heard.words, names=apps,
                           anchor_words=(anchor_words(found["arguments"]) if anchor_words is not None
                                         else anchors(found["arguments"], found["min_anchor_letters"])),
                           function=frozenset(function_words()), found=found)
        if not changes:
            return payload
        raw_words = [dict(w) for w in payload["recognition"]["words"]]
        for change in changes:
            i = change["index"]
            was = raw_words[i]["text"]
            tokens[i] = change["as"]
            raw_words[i] = {**raw_words[i], "text": change["as"],
                            "alternatives": [{"text": was, "delta_log_prob": 0.0},
                                             *(raw_words[i].get("alternatives") or ())]}
            logger.info("[AppRescoring] heard %r beside %r (confidence %.2f): read as the app %r (alike %.2f)",
                        change["heard"], change["anchor"], change["confidence"], change["as"], change["alike"])
        return {**payload, "text": " ".join(tokens),
                "recognition": {**payload["recognition"], "words": raw_words},
                "rescored": [*(payload.get("rescored") or ()), *changes]}
    except Exception:  # noqa: BLE001 -- the turn goes on as it was heard
        logger.debug("[AppRescoring] turn not rescored", exc_info=True)
        return payload


__all__ = ["anchors", "app_names", "apply", "declared_actions", "policy", "rescored"]
