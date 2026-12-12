"""
asr_bias_calibration - a bias weight is applied only to a list it was measured on.

WHY
---
The recogniser's bias weight is measured per microphone
(``jarvis-audiod bench-bias`` -> ``<runtime dir>/asr_bias.jsonl``). On
2026-11-20 it was measured -- 9 -- with the 7 wake phrases. By 2026-11-30
the list in use had grown to 256 phrases, and the same 9 was still applied:
"now's" came out as "notes", "next light" as "next slack". Nothing tied a
weight to the list it had been measured with.

WHAT
----
* **Coverage** (:func:`choose`). Every record calibrates one or more LISTS,
  each at a weight (a stamped record: one per state, ``lists``; an older
  record: its ``phrases`` at its ``weight_per_token``). A live list takes the
  weight of a calibration that COVERS it, within the policy's
  ``asr_bias.drift_guard``: the live list at most ``max_list_size_ratio``
  times the measured one, with at most ``max_unmeasured_fraction`` of its
  phrases never measured (remembered names are covered by count, against
  the made-up names the bench put in their place), for the same microphone
  profile and -- when the record says -- the same model. Of those that cover
  it, the TIGHTEST (the smallest measured list), then the latest.
* **Drift** . No calibration covers it: the weight is the policy's
  ``safe_fallback_weight``, and the drift is noted ONCE per profile and
  state in ``<runtime dir>/asr_bias_drift.jsonl`` (0600; sizes and ratios,
  never a phrase), which the hearing sense reports as one finding.
* **Selection** (:func:`select`), for the bench: from a sweep, the LOWEST
  weight that is below the first weight that inserted anything by the
  policy's ``cliff_safety_margin``, and whose recall is within ``tie_z``
  standard errors of the best such weight -- only with
  ``min_negative_clips`` sentences that had to come out unchanged.
* **Stamp** (:func:`stamp` / :func:`append`). What the bench files: the
  profile, the weight per state, each state's list with its size and
  fingerprint, the model, the made-up memory slots, and the phrases it saw
  inserted (which ``asr_bias_tiers`` then damps). ``weight_per_token`` stays
  the ACTIVE list's weight, so a daemon reading the ledger by itself gets
  the safe one.

Blocking file reads and writes: callers are off the loop. :func:`choose`
and :func:`select` are pure.
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, FrozenSet, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger("JARVIS.AsrBiasCalibration")

LEDGER = "asr_bias.jsonl"
DRIFT_LEDGER = "asr_bias_drift.jsonl"
#: The daemon reads records of this schema (``BiasCalibrationLedger.schema``).
SCHEMA = "asr_bias.2"
DRIFT_SCHEMA = "asr_bias_drift.1"

CALIBRATED = "calibrated"
FALLBACK = "fallback"

_noted: set = set()


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------

def _number(found: Dict[str, Any], key: str, *, least: float = 0.0, most: Optional[float] = None,
            above: bool = True) -> float:
    value = found[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{key} must be a number")
    if (above and not value > least) or (not above and value < least) or (most is not None and value > most):
        raise ValueError(f"{key} is out of range")
    return float(value)


def drift_policy() -> Dict[str, float]:
    """``asr_bias.drift_guard``, validated; raises when it does not hold."""
    from backend.core import policy_file
    found = dict((policy_file.section("asr_bias") or {})["drift_guard"])
    return {"max_list_size_ratio": _number(found, "max_list_size_ratio", least=1.0, above=False),
            "max_unmeasured_fraction": _number(found, "max_unmeasured_fraction", least=0.0, most=1.0, above=False),
            "safe_fallback_weight": _number(found, "safe_fallback_weight", least=0.0, above=False)}


def bench_policy() -> Dict[str, Any]:
    """``asr_bias.bench_selection``, validated; raises when it does not hold."""
    from backend.core import policy_file
    found = dict((policy_file.section("asr_bias") or {})["bench_selection"])
    sweep = sorted({float(w) for w in found["sweep"]})
    if not sweep or any(isinstance(w, bool) or not w > 0 or not math.isfinite(w) for w in sweep):
        raise ValueError("sweep must list weights above 0")
    return {"min_negative_clips": int(_number(found, "min_negative_clips")),
            "cliff_safety_margin": _number(found, "cliff_safety_margin", least=0.0, most=0.99, above=False),
            "tie_z": _number(found, "tie_z", least=0.0, above=False),
            "synthetic_memory_slots": int(_number(found, "synthetic_memory_slots", least=0.0, above=False)),
            "min_free_memory_mb": _number(found, "min_free_memory_mb", least=0.0, above=False),
            "sweep": sweep}


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------

def ledger_path() -> Path:
    from backend.audio.mac_audio_link import runtime_dir
    return runtime_dir() / LEDGER


def drift_path() -> Path:
    from backend.audio.mac_audio_link import runtime_dir
    return runtime_dir() / DRIFT_LEDGER


def _lines(path: Path) -> List[Dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            out.append(record)
    return out


def records(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The calibration ledger's records, oldest first ([] when it is not there)."""
    return _lines(path or ledger_path())


def fingerprint(phrases: Iterable[str]) -> str:
    """A list's identity: its phrases, in order (``asr_context.digest_of``)."""
    from backend.voice.asr_context import digest_of
    return digest_of(list(phrases))


def model_id() -> str:
    """The recogniser's identity: the digest of the installed models' lock
    file ('' when it cannot be read -- then nothing is claimed about it)."""
    import hashlib
    try:
        from backend.audio.mac_audio_daemon import models_lock_path
        return hashlib.sha256(models_lock_path().read_bytes()).hexdigest()[:16]
    except Exception:  # noqa: BLE001
        return ""


@dataclass(frozen=True)
class Calibration:
    """One list a record measured, and the weight it measured for it."""
    profile: str
    phrases: FrozenSet[str]
    weight: float
    state: str = ""
    at: str = ""
    model: str = ""
    memory_slots: int = 0
    order: int = 0                       # its place in the ledger (later is larger)

    @property
    def size(self) -> int:
        return len(self.phrases)


def _weight(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        return None
    return float(value)


def calibrations(found: Sequence[Dict[str, Any]]) -> List[Calibration]:
    """Every list *found* (ledger records, oldest first) calibrates."""
    out: List[Calibration] = []
    for order, record in enumerate(found):
        profile = str(record.get("profile") or "")
        if not profile:
            continue                                  # an old record keyed by a device name: not a profile
        common = dict(profile=profile, at=str(record.get("at") or ""), model=str(record.get("model_id") or ""),
                      order=order)
        lists = record.get("lists")
        if isinstance(lists, dict) and lists:
            for state, entry in lists.items():
                weight = _weight(entry.get("weight_per_token")) if isinstance(entry, dict) else None
                phrases = entry.get("phrases") if isinstance(entry, dict) else None
                if weight is None or not isinstance(phrases, list) or not phrases:
                    continue
                slots = entry.get("memory_slots")
                out.append(Calibration(phrases=frozenset(str(p) for p in phrases), weight=weight, state=str(state),
                                       memory_slots=int(slots) if isinstance(slots, int) and slots > 0 else 0,
                                       **common))
            continue
        weight, phrases = _weight(record.get("weight_per_token")), record.get("phrases")
        if weight is not None and isinstance(phrases, list) and phrases:
            out.append(Calibration(phrases=frozenset(str(p) for p in phrases), weight=weight, **common))
    return out


def measured_insertions(found: Sequence[Dict[str, Any]], profile: str) -> FrozenSet[str]:
    """The phrases the LATEST stamped record for *profile* saw inserted into
    a sentence that did not contain them (``asr_bias_tiers`` damps them)."""
    for record in reversed(list(found)):
        if str(record.get("profile") or "") == profile and isinstance(record.get("inserted"), list):
            return frozenset(str(p) for p in record["inserted"])
    return frozenset()


# ---------------------------------------------------------------------------
# Coverage
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Chosen:
    """The weight for a live list, and why."""
    weight: float
    basis: str                           # CALIBRATED | FALLBACK
    why: str
    calibration: Optional[Calibration] = None
    #: What the nearest calibration fell short by (with FALLBACK).
    drift: Dict[str, Any] = field(default_factory=dict)


def _measure(live: Sequence[str], memory: FrozenSet[str], cal: Calibration) -> Tuple[float, float]:
    """``(size ratio, unmeasured fraction)`` of *live* against *cal*."""
    remembered = [p for p in live if p in memory and p not in cal.phrases]
    unmeasured = [p for p in live if p not in cal.phrases and p not in memory]
    uncovered = len(unmeasured) + max(0, len(remembered) - cal.memory_slots)
    return len(live) / cal.size, uncovered / len(live)


def choose(live: Sequence[str], *, profile: str, memory: Iterable[str] = (), model: str = "",
           known: Sequence[Calibration], found: Dict[str, float]) -> Chosen:
    """The weight for *live* (module docstring: coverage). *memory*: the
    live phrases that are remembered names; *known*: :func:`calibrations`;
    *found*: :func:`drift_policy`."""
    live = list(live)
    fallback = found["safe_fallback_weight"]
    if not live:
        return Chosen(fallback, FALLBACK, "the list is empty")
    names = frozenset(memory)
    mine = [c for c in known if c.profile == profile and (not c.model or not model or c.model == model)]
    if not mine:
        return Chosen(fallback, FALLBACK, f"no calibration for {profile or 'this input'}",
                      drift={"live_size": len(live), "calibrated_size": 0})
    measured = [(c, *_measure(live, names, c)) for c in mine]
    covering = [c for c, ratio, unmeasured in measured
                if ratio <= found["max_list_size_ratio"] and unmeasured <= found["max_unmeasured_fraction"]]
    if covering:
        best = min(covering, key=lambda c: (c.size, -c.order))
        return Chosen(best.weight, CALIBRATED,
                      f"measured {best.at or 'earlier'} on a list of {best.size}", calibration=best)
    nearest, ratio, unmeasured = min(measured, key=lambda m: (m[2], abs(math.log(max(m[1], 1e-9))), -m[0].order))
    return Chosen(fallback, FALLBACK,
                  f"the list of {len(live)} is not the one measured ({nearest.size} phrases {nearest.at or 'earlier'}: "
                  f"{ratio:.2f} times its size, {unmeasured:.0%} of it never measured)",
                  drift={"live_size": len(live), "calibrated_size": nearest.size, "size_ratio": round(ratio, 3),
                         "unmeasured_fraction": round(unmeasured, 3), "calibrated_at": nearest.at})


def note_drift(profile: str, state: str, chosen: Chosen, *, path: Optional[Path] = None,
               session: Optional[str] = None) -> bool:
    """A FALLBACK is noted once per profile and state in this process: one
    WARNING, one record in the drift ledger (0600; no phrase). True when it
    was noted now. NEVER raises."""
    key = (profile, state)
    if chosen.basis != FALLBACK or key in _noted:
        return False
    _noted.add(key)
    logger.warning("[AsrBias] %s on %s: %s. The safe weight %g is in force until it is measured "
                   "(python -m backend.voice.wake_calibration bench --record)",
                   state or "the list", profile or "this input", chosen.why, chosen.weight)
    try:
        record = {"schema": DRIFT_SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "session": session if session is not None else str(os.getpid()), "profile": profile,
                  "state": state, "weight": chosen.weight, **chosen.drift}
        _append(path or drift_path(), record)
    except Exception:  # noqa: BLE001 -- said in the log either way
        logger.debug("[AsrBias] drift not written", exc_info=True)
    return True


def drift_records(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    return [r for r in _lines(path or drift_path()) if r.get("schema") == DRIFT_SCHEMA]


def reset_noted() -> None:
    """Testing seam."""
    _noted.clear()


# ---------------------------------------------------------------------------
# Selection (the bench)
# ---------------------------------------------------------------------------

def select(sweep: Sequence[Dict[str, Any]], found: Dict[str, Any]) -> Dict[str, Any]:
    """The weight a bench files from *sweep* (rows of ``bench-bias``:
    weight_per_token, recalled, positives, false_insertions, negatives), or
    why none: ``{"weight": w | None, "reason", "cliff", "bound", "recalled", "positives"}``."""
    rows = sorted((r for r in sweep if _weight(r.get("weight_per_token")) is not None),
                  key=lambda r: float(r["weight_per_token"]))
    if not rows:
        return {"weight": None, "reason": "nothing was measured"}
    negatives, positives = int(rows[0].get("negatives") or 0), int(rows[0].get("positives") or 0)
    if negatives < found["min_negative_clips"]:
        return {"weight": None, "reason": f"only {negatives} sentence(s) without a target: "
                                          f"{found['min_negative_clips']} are needed to trust a weight"}
    if positives < 1:
        return {"weight": None, "reason": "no clip names a target"}
    dirty = [float(r["weight_per_token"]) for r in rows if int(r.get("false_insertions") or 0) > 0]
    cliff = min(dirty) if dirty else None
    bound = cliff * (1.0 - found["cliff_safety_margin"]) if cliff is not None else None
    safe = [r for r in rows if bound is None or float(r["weight_per_token"]) <= bound]
    if not safe:
        return {"weight": None, "cliff": cliff, "bound": bound,
                "reason": f"every weight tried is within the safety margin of {cliff:g}, where insertions begin"}
    best = max(int(r.get("recalled") or 0) for r in safe)
    rate = best / positives
    tie = found["tie_z"] * math.sqrt(max(2.0 * rate * (1.0 - rate) * positives, 0.0))
    chosen = next(r for r in safe if best - int(r.get("recalled") or 0) <= tie)
    return {"weight": float(chosen["weight_per_token"]), "recalled": int(chosen.get("recalled") or 0),
            "positives": positives, "negatives": negatives, "cliff": cliff, "bound": bound,
            "reason": ("the lowest weight whose recall is level with the best"
                       + (f", below {bound:g} (insertions begin at {cliff:g})" if cliff is not None else
                          "; no weight tried inserted anything"))}


def inserted_phrases(sweep: Sequence[Dict[str, Any]]) -> List[str]:
    """Every phrase any weight of *sweep* put into a file it counted as a
    false insertion: the ACCEPTED completions of that file (``bench-bias``
    reports each reading of the audio as a phrase, ``{"phrase",
    "accepted", ...}``; one that was not accepted changed nothing)."""
    out: List[str] = []
    for row in sweep:
        for f in row.get("files") or ():
            if not f.get("false_insertion"):
                continue
            for c in f.get("completions") or ():
                phrase = str(c.get("phrase") or "").strip() if isinstance(c, dict) else ""
                if phrase and c.get("accepted") is True and phrase not in out:
                    out.append(phrase)
    return out


def stamp(*, profile: str, device: str, lists: Dict[str, Dict[str, Any]], model: str,
          inserted: Sequence[str], daemon_state: str) -> Dict[str, Any]:
    """The record a bench files. *lists*: state -> {phrases, weight_per_token,
    memory_slots, recalled, positives, negatives}; *daemon_state*: the state
    whose weight a daemon reading the ledger by itself applies."""
    out_lists = {}
    for state, entry in lists.items():
        phrases = [str(p) for p in entry["phrases"]]
        out_lists[state] = {**{k: v for k, v in entry.items() if k != "phrases"}, "phrases": phrases,
                            "bias_list_size": len(phrases), "bias_list_fingerprint": fingerprint(phrases)}
    return {"schema": SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "profile": profile,
            "input_device": device, "model_id": model, "lists": out_lists,
            "tier_weights": {state: e["weight_per_token"] for state, e in out_lists.items()},
            "weight_per_token": out_lists[daemon_state]["weight_per_token"], "inserted": list(inserted)}


def _append(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(record, sort_keys=True) + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)


def append(record: Dict[str, Any], path: Optional[Path] = None) -> Path:
    """File *record* in the calibration ledger (0600)."""
    target = path or ledger_path()
    _append(target, record)
    return target


__all__ = ["CALIBRATED", "Calibration", "Chosen", "FALLBACK", "append", "bench_policy", "calibrations", "choose",
           "drift_path", "drift_policy", "drift_records", "fingerprint", "inserted_phrases", "ledger_path",
           "measured_insertions", "model_id", "note_drift", "records", "select", "stamp"]
