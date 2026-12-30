"""waterfall -- where the seconds of a turn went, from the turns ``turn_trace`` kept.

Voice, in the order it happens; every stage is a difference of two recorded moments, so the stages
of one turn add up to its whole:

* ``end_of_turn``   you stopped speaking -> JARVIS decided you had finished
* ``transcribe``    -> the recogniser's final words
* ``hand_over``     -> the words reached the kernel
* ``think``         -> the first brain's first token (routing, memory, the speaker's turn rule, the model)
* ``first_line``    -> the first speakable line was handed to the voice
* ``voice_out``     -> the first sound

``speaker_id`` runs beside them (it begins while you speak), so it is shown and never added. A turn that
lacks a moment is left out of that stage; ``n`` says how many turns a figure is made of. A reply spoken
before any model answered ("One second.") would make ``think`` negative: it ends at the earlier of the two.

Sight and action are the turn's own named stages (``screen.capture``, ``vision.chat``, ``hands.*`` ...).
How fast a changed screen is NOTICED is not in a turn at all: live, nothing watches the screen between
turns (``sight.continuous_egress_terms_verified`` is off). ``scripts.benchmarks.sight level1`` measures it.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Dict, Iterable, List, Mapping, Optional

VOICE = ("end_of_turn", "transcribe", "hand_over", "think", "first_line", "voice_out")
WHOLE, SPEAKER = "you stopped -> first sound", "speaker_id (beside)"
SIGHT = ("screen.", "vision.", "hands.", "app.", "step.", "spatial")
QUANTILES = (0.5, 0.95, 0.99, 0.999)
Row = Mapping[str, Any]


def _less(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else a - b


def stages(turn: Row) -> Dict[str, Optional[float]]:
    """One turn's stages in ms; None for one it did not record."""
    speech, at = turn.get("speech") or {}, turn.get("milestones") or {}
    waited, words, final = (speech.get(k) for k in ("endpoint_wait_ms", "finalize_ms", "end_of_speech_to_words_ms"))
    sound, line = at.get("first_sound"), at.get("first_line")
    tokens = [ms for name, ms in at.items() if name.endswith("_first_token")]
    ready = min([ms for ms in (min(tokens, default=None), line if line is not None else sound) if ms is not None],
                default=None)
    spoke = line if line is not None else None
    return {"end_of_turn": waited, "transcribe": words,
            "hand_over": None if None in (waited, words, final) else final - waited - words,
            "think": ready, "first_line": _less(spoke, ready), "voice_out": _less(sound, spoke),
            WHOLE: None if sound is None or final is None else final + sound,
            SPEAKER: at.get("speaker_known")}


def spread(values: Iterable[float]) -> Dict[str, Any]:
    """n, p50, p95, p99, p99.9 and the most. With few values the high quantiles are the most: n says so."""
    from backend.core.sovereign_observer.report import quantile

    found = list(values)
    named = {f"p{q * 100:g}": round(quantile(found, q) or 0.0, 1) for q in QUANTILES} if found else {}
    return {"n": len(found), **named, **({"max": round(max(found), 1)} if found else {})}


def voice(turns: List[Row]) -> Dict[str, Dict[str, Any]]:
    each = [stages(turn) for turn in turns]
    return {name: spread(one[name] for one in each if one[name] is not None) for name in (*VOICE, WHOLE, SPEAKER)}


def named(turns: List[Row], prefixes: Iterable[str] = ("",)) -> Dict[str, Dict[str, Any]]:
    """Every stage whose name begins with one of *prefixes*, the slowest median first."""
    wanted, found = tuple(prefixes), defaultdict(list)
    for turn in turns:
        for span in turn.get("spans") or ():
            if str(span.get("name") or "").startswith(wanted):
                found[str(span["name"])].append(float(span.get("ms") or 0.0))
    rows = {name: spread(values) for name, values in found.items()}
    return dict(sorted(rows.items(), key=lambda item: -item[1]["p50"]))
