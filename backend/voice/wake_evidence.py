"""
wake_evidence - how often the assistant's name is heard, and how close the
recogniser came when it was not.

WHY
---
Whether a turn was addressed to an assistant is decided on its transcript
(``agent_registry.route_by_wake_word``). A turn whose name the recogniser
misheard is ignored, and nothing recorded that it happened: the turns the
assistant kept (``voice_memory``) are only the ones it heard. The miss rate
could not be measured, so it could not be fixed.

WHAT
----
For every turn the voice loop decides on, one row: the outcome (the name was
in the words, a follow-up that needed none, no name required, or IGNORED),
the input's acoustic profile (``asr_context.profile`` in the daemon's status,
the same key ``asr_bias.jsonl`` calibrations are filed under), the bias weight
in force, and -- from the daemon's ``turn_end`` ``bias`` report -- each reading
of the audio as a wake phrase the decoder judged: a COMPLETE reading (it spelled
the whole phrase: whether it won, the per-letter shortfall it lost by) or a
PARTIAL one (it began the phrase and left it: how far it got and by how far it
trailed), and where in the transcript it began.

No words and no audio are kept: a phrase recorded is always one of the
assistants' own wake phrases (``asr_context.agent_phrases``, the list the
recogniser is biased with), or the start of one, never anything else the user
said.

The file is ``<data_dir>/voice/wake_evidence.jsonl`` (``StateDirs``), bounded
at ``JARVIS_WAKE_EVIDENCE_MAX_ROWS`` rows (default 5000; the oldest half is
dropped when it reaches twice that). Writes are off the event loop and never
raise into the turn.

    python -m backend.voice.wake_evidence            # per profile
    python -m backend.voice.wake_evidence --json
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]

logger = logging.getLogger("JARVIS.WakeEvidence")

SCHEMA = "wake_evidence.1"
#: The voice loop's outcomes for a turn, as recorded.
NAMED = "named"            # an assistant's name is in the words
FOLLOWUP = "followup"      # inside the follow-up window: no name needed
UNREQUIRED = "unrequired"  # JARVIS_VOICE_WAKE_REQUIRED is off
IGNORED = "ignored"        # no name, none required by context: not a command
OUTCOMES = (NAMED, FOLLOWUP, UNREQUIRED, IGNORED)

_LOCK = threading.Lock()


def path() -> Path:
    """``JARVIS_WAKE_EVIDENCE_PATH``, else ``<data_dir>/voice/wake_evidence.jsonl``."""
    raw = (os.environ.get("JARVIS_WAKE_EVIDENCE_PATH") or "").strip()
    return Path(raw).expanduser() if raw else _state_dirs().data_dir / "voice" / "wake_evidence.jsonl"


def max_rows() -> int:
    """Rows kept (``JARVIS_WAKE_EVIDENCE_MAX_ROWS``, default 5000; 0 records nothing)."""
    raw = (os.environ.get("JARVIS_WAKE_EVIDENCE_MAX_ROWS") or "").strip()
    try:
        return max(0, int(raw)) if raw else 5000
    except ValueError:
        logger.warning("[WakeEvidence] invalid JARVIS_WAKE_EVIDENCE_MAX_ROWS=%r; using 5000", raw)
        return 5000


def wake_phrases() -> frozenset:
    """The assistants' wake phrases, normalised as the decoder spells them:
    the same list the recogniser is biased with. NEVER raises."""
    try:
        from backend.voice.asr_context import agent_phrases, normalize_phrase
        return frozenset(p for p in (normalize_phrase(x) for x in agent_phrases()) if p)
    except Exception:  # noqa: BLE001 -- no registry: no wake phrase is recognised
        logger.debug("[WakeEvidence] wake phrases unavailable", exc_info=True)
        return frozenset()


def _finite(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    f = float(v)
    return f if math.isfinite(f) else None


COMPLETE, PARTIAL = "complete", "partial"


def _position(v: Any) -> Optional[int]:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def readings(bias: Any, phrases: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """The wake-phrase readings in a ``turn_end`` ``bias`` report, each with
    where it began. Complete: the phrase, whether it won, its per-letter
    shortfall. Partial: the wake phrase it began, the share of its letters
    spelled, the shortfall when it left. Anything malformed is skipped, never
    guessed; a partial that is not the start of a wake phrase is not kept."""
    if not isinstance(bias, dict):
        return []
    wanted = wake_phrases() if phrases is None else frozenset(phrases)
    from backend.voice.asr_context import normalize_phrase
    out: List[Dict[str, Any]] = []
    for c in bias.get("completions") or ():
        if not isinstance(c, dict):
            continue
        phrase = normalize_phrase(c.get("phrase"))
        deficit = _finite(c.get("deficit_per_letter"))
        if phrase not in wanted or deficit is None or not isinstance(c.get("accepted"), bool):
            continue
        out.append({"kind": COMPLETE, "phrase": phrase, "accepted": c["accepted"],
                    "deficit_per_letter": round(deficit, 6), "at_token": _position(c.get("at_token"))})
    for c in bias.get("partials") or ():
        if not isinstance(c, dict):
            continue
        prefix = normalize_phrase(c.get("prefix"))
        deficit = _finite(c.get("deficit_per_letter"))
        # The shortest wake phrase it is the start of: what it was on its way to.
        began = sorted((w for w in wanted if prefix and w.startswith(prefix)), key=len)
        if not began or deficit is None:
            continue
        letters = lambda t: sum(1 for ch in t if not ch.isspace())  # noqa: E731
        out.append({"kind": PARTIAL, "phrase": began[0], "accepted": False,
                    "progress": round(letters(prefix) / max(1, letters(began[0])), 4),
                    "deficit_per_letter": round(deficit, 6), "at_token": _position(c.get("at_token"))})
    return out


def row(outcome: str, *, profile: Optional[str], device: Optional[str], weight: Any, bias: Any,
        phrases: Optional[Iterable[str]] = None, at: Optional[float] = None) -> Dict[str, Any]:
    """One turn's evidence (pure). *bias* None means the daemon sent no report
    (an unbiased recogniser, or its final pass failed): recorded as such."""
    if outcome not in OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r}")
    return {"schema": SCHEMA, "at": time.time() if at is None else at, "outcome": outcome,
            "profile": profile or None, "device": device or None, "weight_per_token": _finite(weight),
            "reported": isinstance(bias, dict), "wake": readings(bias, phrases)}


def append(rec: Dict[str, Any], file: Optional[Path] = None) -> None:
    """Append *rec*, keeping the file bounded. Blocking: call off the loop.
    NEVER raises."""
    limit = max_rows()
    if limit == 0:
        return
    target = file or path()
    try:
        with _LOCK:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, sort_keys=True) + "\n")
            # Bounded by rewriting the newest *limit* rows once the file holds
            # twice that: amortised, and never a partial file (atomic replace).
            lines = target.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2 * limit:
                tmp = target.with_suffix(target.suffix + ".tmp")
                tmp.write_text("\n".join(lines[-limit:]) + "\n", encoding="utf-8")
                os.replace(tmp, target)
    except Exception:  # noqa: BLE001 -- evidence never costs a turn
        logger.debug("[WakeEvidence] not recorded", exc_info=True)


async def note(outcome: str, **kw: Any) -> None:
    """Record a turn off the event loop. NEVER raises."""
    try:
        rec = row(outcome, **kw)
    except Exception:  # noqa: BLE001
        logger.debug("[WakeEvidence] bad row", exc_info=True)
        return
    from backend.core.async_offload import call_off_loop
    try:
        await call_off_loop(append, rec)
    except Exception:  # noqa: BLE001
        logger.debug("[WakeEvidence] not recorded", exc_info=True)


def load(file: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Every well-formed row, oldest first. NEVER raises."""
    try:
        text = (file or path()).read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and r.get("schema") == SCHEMA and r.get("outcome") in OUTCOMES:
            out.append(r)
    return out


def _quantiles(xs: Sequence[float]) -> Optional[Dict[str, float]]:
    if not xs:
        return None
    s = sorted(xs)
    pick = lambda q: s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))]  # noqa: E731
    return {"min": round(s[0], 4), "median": round(pick(0.5), 4), "max": round(s[-1], 4)}


def summary(rows: Sequence[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """Per profile: turns by outcome, and among the ignored turns those the
    decoder also read as a wake phrase (it lost) -- the misses a sound-based
    decision would weigh -- with the shortfalls they lost by. Pure."""
    by: Dict[str, Dict[str, Any]] = defaultdict(lambda: {"turns": 0, "outcomes": {o: 0 for o in OUTCOMES},
                                                         "unreported": 0, "ignored_near_misses": 0,
                                                         "near_miss_deficits": [], "named_deficits": [],
                                                         "partial_progress": []})
    for r in rows:
        d = by[str(r.get("profile") or "(unknown input)")]
        d["turns"] += 1
        d["outcomes"][r["outcome"]] += 1
        if not r.get("reported"):
            d["unreported"] += 1
        wake = r.get("wake") or ()
        lost = [w["deficit_per_letter"] for w in wake if not w.get("accepted") and w.get("kind", COMPLETE) == COMPLETE]
        began = [w for w in wake if w.get("kind") == PARTIAL]
        won = [w["deficit_per_letter"] for w in wake if w.get("accepted")]
        if r["outcome"] == IGNORED and (lost or began):
            d["ignored_near_misses"] += 1
        if r["outcome"] == IGNORED and lost:
            d["near_miss_deficits"].append(min(lost))
        if r["outcome"] == IGNORED and began:
            d["partial_progress"].append(max(w["progress"] for w in began))
        d["named_deficits"].extend(won)
    out = {}
    for k, d in by.items():
        out[k] = {**{x: d[x] for x in ("turns", "outcomes", "unreported", "ignored_near_misses")},
                  "near_miss_deficit_per_letter": _quantiles(d["near_miss_deficits"]),
                  "partial_progress": _quantiles(d["partial_progress"]),
                  "won_deficit_per_letter": _quantiles(d["named_deficits"])}
    return out


def render(s: Dict[str, Dict[str, Any]]) -> List[str]:
    if not s:
        return [f"no turns recorded yet ({path()})"]
    lines = [f"wake evidence ({path()}):"]
    for k, d in sorted(s.items()):
        o = d["outcomes"]
        lines.append(f"  {k}: {d['turns']} turn(s) -- named {o[NAMED]}, follow-up {o[FOLLOWUP]}, "
                     f"no name required {o[UNREQUIRED]}, ignored {o[IGNORED]}")
        lines.append(f"    ignored turns the decoder also read (or began to read) as a wake phrase: "
                     f"{d['ignored_near_misses']}"
                     + (f"; whole phrase lost by {d['near_miss_deficit_per_letter']} per letter"
                        if d["near_miss_deficit_per_letter"] else "")
                     + (f"; part of it read, {d['partial_progress']} of its letters" if d["partial_progress"] else ""))
        if d["unreported"]:
            lines.append(f"    {d['unreported']} turn(s) without the decoder's report (older daemon or a failed pass)")
    return lines


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="How often the assistant's name is heard, per input profile.")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    s = summary(load())
    print(json.dumps(s, indent=2) if args.json else "\n".join(render(s)))
    return 0


__all__ = ["COMPLETE", "FOLLOWUP", "IGNORED", "NAMED", "OUTCOMES", "PARTIAL", "SCHEMA", "UNREQUIRED", "append",
           "load", "max_rows",
           "note", "path", "readings", "render", "row", "summary", "wake_phrases"]

if __name__ == "__main__":
    sys.exit(main())
