"""
asr_bias_ledger - which phrases the recogniser hears in the room rather than from the user.

A phrase the recogniser is biased toward can teach it to hear that phrase in
anything: 2026-11-24/25, "the dock" was in the list, and a video playing in the
room came out as "the dock the dock the dock ..." -- dozens of transcripts not
said to JARVIS. Here every finished transcript counts a SIGHTING of each listed
phrase it contains: addressed (said to JARVIS) or not. Sightings decay with a
half-life, so the counts are a recent rate. A phrase whose unaddressed sightings
spike -- at least ``spike_min_unaddressed``, and ``spike_ratio`` times its
addressed ones (plus one) -- is QUARANTINED: left out of the list for
``quarantine_s``, doubled on each relapse up to ``max_quarantine_s``.

It damps itself: a quarantined phrase no longer biases the recogniser, so the
sightings it induced stop, the counts decay, and it comes back -- and if the
bias was the cause, it spikes again and stays out longer.

The ledger is kept in StateDirs (``<data>/asr_bias/sightings.json``, 0600,
written atomically off the loop) so a restart does not forget a quarantine.
Every public function NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import json
import logging
import math
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_STATE: Dict[str, Any] = {"loaded": False, "phrases": {}}
_WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def policy() -> Optional[Dict[str, float]]:
    """``asr_bias``'s spike settings, or None when the policy does not hold
    them (nothing is then quarantined, and that is said once)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_bias")
        keys = ("spike_half_life_s", "spike_min_unaddressed", "spike_ratio", "quarantine_s", "max_quarantine_s")
        out = {k: float(found[k]) for k in keys}
        if any(v <= 0 for v in out.values()):
            raise ValueError("every spike setting is positive")
        return out
    except Exception as exc:  # noqa: BLE001
        if not _STATE.get("said"):
            _STATE["said"] = True
            logger.warning("[AsrBias] asr_bias spike settings are not in the policy (%s): nothing is quarantined", exc)
        return None


def ledger_path() -> Path:
    return _sd.get().data_dir / "asr_bias" / "sightings.json"


def _words(text: str) -> tuple:
    return tuple(w.casefold() for w in _WORDS.findall(text or ""))


def _contains(words: tuple, phrase_words: tuple) -> bool:
    n = len(phrase_words)
    return bool(n) and any(words[i:i + n] == phrase_words for i in range(len(words) - n + 1))


def _load() -> None:
    if _STATE["loaded"]:
        return
    _STATE["loaded"] = True
    try:
        data = json.loads(ledger_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("phrases"), dict):
            _STATE["phrases"] = {str(k): dict(v) for k, v in data["phrases"].items() if isinstance(v, dict)}
    except FileNotFoundError:
        pass
    except Exception:  # noqa: BLE001 -- an unreadable ledger starts empty
        logger.debug("[AsrBias] sightings ledger not read", exc_info=True)


def _decayed(entry: Dict[str, Any], now: float, half_life: float) -> None:
    dt = max(0.0, now - float(entry.get("t", now)))
    if dt:
        k = math.pow(0.5, dt / half_life)
        entry["a"] = float(entry.get("a", 0.0)) * k
        entry["u"] = float(entry.get("u", 0.0)) * k
    entry["t"] = now


def note(text: str, *, addressed: bool, phrases: Iterable[str], now: Optional[float] = None) -> bool:
    """One finished transcript: count a sighting of each of *phrases* (the
    list the recogniser holds) it contains. True when the set of quarantined
    phrases changed (the caller rebuilds its list). NEVER raises."""
    found = policy()
    if found is None:
        return False
    try:
        now = time.time() if now is None else now
        words = _words(text)
        changed = False
        with _LOCK:
            _load()
            book = _STATE["phrases"]
            for phrase in {p for p in phrases if p}:
                if not _contains(words, _words(phrase)):
                    continue
                entry = book.setdefault(phrase, {"a": 0.0, "u": 0.0, "t": now, "q": 0.0, "r": 0})
                _decayed(entry, now, found["spike_half_life_s"])
                entry["a" if addressed else "u"] += 1.0
                if (float(entry.get("q", 0.0)) <= now and entry["u"] >= found["spike_min_unaddressed"]
                        and entry["u"] >= found["spike_ratio"] * (entry["a"] + 1.0)):
                    hold = min(found["max_quarantine_s"], found["quarantine_s"] * (2 ** int(entry.get("r", 0))))
                    entry["q"], entry["r"] = now + hold, int(entry.get("r", 0)) + 1
                    changed = True
                    logger.warning("[AsrBias] %r is heard far more in what was not said to JARVIS (%.1f) than in "
                                   "what was (%.1f): out of the recogniser's list for %.0f h", phrase, entry["u"],
                                   entry["a"], hold / 3600)
            _prune(book, now, found["spike_half_life_s"])
        return changed
    except Exception:  # noqa: BLE001
        logger.debug("[AsrBias] sighting not counted", exc_info=True)
        return False


def _prune(book: Dict[str, Dict[str, Any]], now: float, half_life: float) -> None:
    """Forget phrases whose sightings have decayed to nothing and that are not held."""
    for phrase in [p for p, e in book.items() if float(e.get("q", 0.0)) <= now]:
        entry = book[phrase]
        _decayed(entry, now, half_life)
        if entry["a"] + entry["u"] < 0.01 and not entry.get("r"):
            del book[phrase]


def quarantined(now: Optional[float] = None) -> Set[str]:
    """The phrases out of the recogniser's list now. NEVER raises."""
    try:
        now = time.time() if now is None else now
        with _LOCK:
            _load()
            return {p for p, e in _STATE["phrases"].items() if float(e.get("q", 0.0)) > now}
    except Exception:  # noqa: BLE001
        return set()


def released(now: Optional[float] = None) -> Dict[str, float]:
    """Each phrase that has been quarantined and is out again -> when it was
    let out (its hold's end). What promotes a phrase again must be newer than
    that, or the same evidence would put it back in the room every hold
    (``asr_context.corrected_phrases``). NEVER raises."""
    try:
        now = time.time() if now is None else now
        with _LOCK:
            _load()
            return {p: float(e.get("q", 0.0)) for p, e in _STATE["phrases"].items()
                    if int(e.get("r", 0) or 0) > 0 and float(e.get("q", 0.0)) <= now}
    except Exception:  # noqa: BLE001
        return {}


def save() -> bool:
    """Write the ledger atomically (0600): blocking -- call it off the loop. NEVER raises."""
    try:
        with _LOCK:
            data = json.dumps({"phrases": _STATE["phrases"]}, separators=(",", ":"), sort_keys=True)
        path = ledger_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".sightings.", dir=str(path.parent))   # created 0600: owner only
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return True
    except Exception:  # noqa: BLE001
        logger.debug("[AsrBias] sightings ledger not written", exc_info=True)
        return False


def reset_for_tests() -> None:
    with _LOCK:
        _STATE.clear()
        _STATE.update({"loaded": False, "phrases": {}})


__all__ = ["ledger_path", "note", "policy", "quarantined", "reset_for_tests", "save"]
