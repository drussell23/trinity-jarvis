"""
hearing_outcomes - how an unsure hearing turned out, kept as labelled, scrubbed evidence (D-4.5, Part A).

The arbiter (D-4.3) and the confirm-back (D-4.4) resolve a doubt; here what
became of it is kept, for the mishearing sensor (Part B) to learn from. Two
tiers of label, never mixed:

* **Tier A -- verified** (the user answered a confirm-back, ``hearing_confirm``):
  ``confirmed_yes`` (the reading was right), ``rejected_no`` (it was wrong),
  ``rejected_with_correction`` (wrong, and the reply says what was meant:
  "no, I said four fifty" -- the words after the grounded "no" that sound
  alike the doubted span; an exact gold pair), ``expired_or_unrelated``
  (never answered: ambiguous, kept apart).
* **Tier B -- implicit** (``implicit_correction``): the user's NEXT turn,
  after one that was unsure or went unfulfilled, said again what was meant.
  Precision first, from several signals at once: the next turn began within
  ``implicit_gap_s`` of the last one's end, AND the two hearings overlap
  word by word (``spoken_names.words_alike``) at least ``implicit_overlap_min`` -- a lower bar,
  ``implicit_overlap_min_after_cut``, only when the next turn cut JARVIS's
  reply short (the repair cue) -- AND they differ. A turn that answered a
  confirm-back is Tier A's, never Tier B's. Two ordinary questions in a row
  do not overlap, and are never labelled.

A record holds what Part B clusters on and a fixture needs, and nothing of
the person: the heard and meant texts and each confusion pair (heard ->
meant, its ``kind``: substitution / split / merge, numeric, at the
``wake_junction``), the lattice summary (per word: confidence, state,
junction, how many alternatives), the arbiter's changed spans, the
``mic_profile`` (the device's transport and a hash of its stable key, never
its name), the ``snr_band`` (the policy's edges), the run (``session``) and
the time. Every text passes through THE seam (``voice_memory.scrub``: the
egress redactor, spoken tier, fail-closed); a record in which it found
anything keeps numbers only (``redacted``) -- a secret span never feeds a
bias list or a fixture.

The ledger is owner-only (``bounded_ledger``: StateDirs data, 0600, synced),
written off the loop, bounded by the policy. Only turns whose speaker
standing the recognition ledger records (``asr_evidence.record_standings``)
are kept. Every public function NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import asyncio
import difflib
import hashlib
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from backend.core.bounded_ledger import BoundedLedger
from backend.core.run_id import RUN

logger = logging.getLogger(__name__)

CONFIRMED_YES = "confirmed_yes"
REJECTED_NO = "rejected_no"
REJECTED_WITH_CORRECTION = "rejected_with_correction"
EXPIRED_OR_UNRELATED = "expired_or_unrelated"
#: A no to ONE question that asked both for approval of a risky step and
#: whether JARVIS heard right (``consent_lattice``): it may decline the risk,
#: not the hearing -- kept apart, never evidence against the recogniser.
REJECTED_COMBINED_AMBIGUOUS = "rejected_combined_ambiguous"
IMPLICIT_CORRECTION = "implicit_correction"
TIER_A = (CONFIRMED_YES, REJECTED_NO, REJECTED_WITH_CORRECTION, EXPIRED_OR_UNRELATED, REJECTED_COMBINED_AMBIGUOUS)
SUBSTITUTION, SPLIT, MERGE = "substitution", "split", "merge"

#: This run of JARVIS: what "multi-session" recurrence counts (``core.run_id``: one id per
#: run, shared by every sense's ledger).
SESSION = RUN

_SAID: Set[str] = set()
_PENDING: Set["asyncio.Task[Any]"] = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def policy() -> Optional[Dict[str, Any]]:
    """``asr_outcomes``, validated; None when it does not hold (nothing is kept, said once)."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_outcomes")
        out = {"max_records": int(found["max_records"]), "max_age_s": float(found["max_age_s"]),
               "implicit_gap_s": float(found["implicit_gap_s"]),
               "implicit_overlap_min": float(found["implicit_overlap_min"]),
               "implicit_overlap_min_after_cut": float(found["implicit_overlap_min_after_cut"]),
               "snr_band_edges_db": [float(e) for e in found["snr_band_edges_db"]],
               "mic_hash_chars": int(found["mic_hash_chars"])}
        if out["max_records"] <= 0 or out["max_age_s"] <= 0 or out["implicit_gap_s"] <= 0:
            raise ValueError("positive bounds and gap")
        for k in ("implicit_overlap_min", "implicit_overlap_min_after_cut"):
            if not 0.0 < out[k] <= 1.0:
                raise ValueError(f"{k} in (0, 1]")
        if out["implicit_overlap_min_after_cut"] > out["implicit_overlap_min"]:
            raise ValueError("the repair cue lowers the overlap bar, never raises it")
        if out["snr_band_edges_db"] != sorted(set(out["snr_band_edges_db"])):
            raise ValueError("snr_band_edges_db ascending, distinct")
        if not 4 <= out["mic_hash_chars"] <= 64:
            raise ValueError("mic_hash_chars in [4, 64]")
        return out
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[HearingOutcomes] asr_outcomes is not in the policy (%s): no outcome is kept", exc)
        return None


def ledger_path() -> Path:
    return _sd.get().data_dir / "asr_evidence" / "outcomes.json"


def _bounds() -> Optional[Dict[str, Any]]:
    found = policy()
    return None if found is None else {"max_records": found["max_records"], "max_age_s": found["max_age_s"]}


_LEDGER = BoundedLedger("asr_outcomes.1", lambda: ledger_path(), _bounds)


def records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The kept outcomes inside the policy's bounds, oldest first -- what Part B reads."""
    return _LEDGER.records(now)


# -- what a turn's hearing was --------------------------------------------------------------------

@dataclass(frozen=True)
class Span:
    start: int
    end: int
    heard: str
    meant: str


@dataclass(frozen=True)
class Evidence:
    """One turn's hearing, as Part B and a fixture need it (unscrubbed: it
    lives in memory with its turn; :func:`_entry` scrubs what is kept)."""

    turn: str
    heard: str
    reading: str = ""
    spans: Tuple[Span, ...] = ()
    lattice: Tuple[Dict[str, Any], ...] = ()
    junction: Tuple[int, ...] = ()
    mic_profile: str = ""
    snr_db: Optional[float] = None
    standing: str = ""


def mic_profile(device: Any, found: Optional[Mapping[str, Any]] = None) -> str:
    """The microphone, as it may be kept: its transport and a hash of its
    stable key -- never the name a headset gives itself. "" when unknown."""
    found = found if found is not None else policy()
    key = str(getattr(device, "key", "") or "")
    if not key or found is None:
        return ""
    transport = str(getattr(device, "transport", "") or "unknown")
    return f"{transport}:{hashlib.sha256(key.encode('utf-8')).hexdigest()[:found['mic_hash_chars']]}"


def snr_band(snr_db: Optional[float], edges: Sequence[float]) -> str:
    """The band *snr_db* falls in, by the policy's edges ("unknown" when not measured)."""
    if snr_db is None or isinstance(snr_db, bool) or not isinstance(snr_db, (int, float)):
        return "unknown"
    low = None
    for edge in edges:
        if snr_db < edge:
            return f"<{edge:g}" if low is None else f"{low:g}-{edge:g}"
        low = edge
    return f">={low:g}" if low is not None else "any"


def evidence_of(utterance: Any) -> Optional[Evidence]:
    """The hearing *utterance* carries (its recognition, second hearing,
    checked reading, device, acoustics). None when it carries no recognition. NEVER raises."""
    try:
        recognition = getattr(utterance, "recognition", None)
        if recognition is None:
            return None
        from backend.voice import hypothesis_lattice
        hearing = getattr(utterance, "second_hearing", None)
        reading = getattr(utterance, "contextual_reading", None)
        lattice = hypothesis_lattice.build(recognition, getattr(hearing, "second", None) if hearing else None)
        slots = tuple({"confidence": round(float(s.confidence), 4), "state": s.state,
                       "wake_junction": bool(s.wake_junction), "alternatives": len(s.alternatives),
                       "word": s.heard} for s in (lattice.slots if lattice is not None else ()))
        spans = tuple(Span(c.start, c.end, c.old, c.new) for c in (reading.changes if reading is not None else ()))
        acoustics = getattr(utterance, "acoustics", None) or {}
        snr = acoustics.get("snr_db") if isinstance(acoustics, Mapping) else None
        return Evidence(turn=str(getattr(utterance, "turn_id", "") or ""),
                        heard=" ".join(w.text for w in recognition.words),
                        reading=reading.text if reading is not None else "",
                        spans=spans, lattice=slots,
                        junction=tuple(i for i, s in enumerate(slots) if s["wake_junction"]),
                        mic_profile=mic_profile(getattr(utterance, "device", None)), snr_db=snr)
    except Exception:  # noqa: BLE001
        logger.debug("[HearingOutcomes] the hearing could not be read", exc_info=True)
        return None


# -- confusion pairs ------------------------------------------------------------------------------

def _kind(heard: str, meant: str) -> str:
    h, m = len(heard.split()), len(meant.split())
    return SUBSTITUTION if h == m else (SPLIT if m > h else MERGE)


def _pair(heard: str, meant: str, start: int, end: int, junction: Sequence[int]) -> Dict[str, Any]:
    return {"heard": heard, "meant": meant, "kind": _kind(heard, meant),
            "numeric": any(ch.isdigit() for ch in heard + meant),
            "wake_junction": any(start <= i <= end for i in junction)}


def aligned_pairs(heard: str, meant: str, junction: Sequence[int] = ()) -> List[Dict[str, Any]]:
    """The spans where two hearings of one request differ, word by word."""
    a, b = heard.split(), meant.split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=[w.lower() for w in a], b=[w.lower() for w in b],
                                                      autojunk=False).get_opcodes():
        if op != "equal":
            out.append(_pair(" ".join(a[i1:i2]), " ".join(b[j1:j2]), i1, max(i1, i2 - 1), junction))
    return out


def correction_in(instead: str, evidence: Evidence) -> List[Dict[str, Any]]:
    """The gold pair a "no, I said ..." names: *instead* (the user's own
    words for what they meant, judged and code-checked by
    ``intent_audit.consent_reply``) paired with the ONE doubted span it
    corrects -- the only one, or the one it shares the most alike words
    with (``spoken_names.words_alike``, against what was heard or read
    there), strictly more than any other. [] when it names nothing new, or
    shares no word with any span, or as many with two."""
    from backend.core.spoken_names import words_alike

    meant = " ".join((instead or "").split()).strip(".,;:!?")
    if not meant or not evidence.spans:
        return []
    if len(evidence.spans) == 1:
        span = evidence.spans[0]
    else:
        scored = sorted(((max(words_alike(s.heard, meant), words_alike(s.meant, meant)), i)
                         for i, s in enumerate(evidence.spans)), reverse=True)
        if scored[0][0] == scored[1][0]:          # as alike two (none alike at all is a tie at 0)
            return []
        span = evidence.spans[scored[0][1]]
    if meant.lower() in (span.meant.lower(), span.heard.lower()):
        return []
    return [_pair(span.heard, meant, span.start, span.end, evidence.junction)]


# -- the record --------------------------------------------------------------------------------

def _turn_ref(utterance: str) -> Optional[str]:
    """The ``v-N`` of the spoken turn that answered the words *utterance*
    (``turn_trace.ref_of``) -- looked up by the words, never taken from the
    running context: an implicit correction is judged during the NEXT turn.
    None when no turn answered them in this process (or it is forgotten)."""
    from backend.core import turn_spine, turn_trace
    return turn_spine.stamp(turn_trace.ref_of(utterance=str(utterance or "")))


def _entry(outcome: str, evidence: Evidence, *, meant: str, pairs: List[Dict[str, Any]], now: float,
           found: Mapping[str, Any]) -> Dict[str, Any]:
    """The record as it may be kept: numbers only when any text of it held a secret."""
    from backend.core.voice_memory import scrub

    texts = [evidence.heard, evidence.reading, meant] + [p[k] for p in pairs for k in ("heard", "meant")] \
        + [s.get("word", "") for s in evidence.lattice]
    _clean, found_secrets = scrub(" \n ".join(t for t in texts if t))
    out: Dict[str, Any] = {
        "at": round(now, 3), "session": SESSION, "turn": evidence.turn, "turn_ref": _turn_ref(evidence.turn),
        "outcome": outcome,
        "tier": "A" if outcome in TIER_A else "B", "mic_profile": evidence.mic_profile,
        "snr_band": snr_band(evidence.snr_db, found["snr_band_edges_db"]),
        "wake_junction": any(p["wake_junction"] for p in pairs),
        "arbiter_changes": len(evidence.spans),
        "lattice": [{k: v for k, v in s.items() if k != "word"} for s in evidence.lattice],
    }
    if found_secrets:
        out["redacted"] = True                       # no word of a hearing that held a secret
        return out
    out.update(heard=evidence.heard, reading=evidence.reading, meant=meant, pairs=pairs,
               words=[s.get("word", "") for s in evidence.lattice])
    return out


def _keep(entry: Dict[str, Any]) -> None:
    """Written off the loop: a task when a loop runs (held until done), else now."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        if _LEDGER.keep(entry):
            _notify()
        return
    task = loop.create_task(asyncio.to_thread(_LEDGER.keep, entry))
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)
    task.add_done_callback(lambda t: _told_recogniser(t))


def _told_recogniser(task: Any) -> None:
    """The write, done off the loop: when it kept the record, :func:`_notify`. NEVER raises."""
    try:
        if not task.cancelled() and task.exception() is None and task.result():
            _notify()
    except Exception:  # noqa: BLE001
        logger.debug("[HearingOutcomes] recogniser not told", exc_info=True)


def _notify() -> None:
    """A record was kept: the recogniser's list is rebuilt from it before
    the next turn (``asr_context``: what the user corrected). NEVER raises."""
    try:
        from backend.voice import asr_context
        asr_context.note_outcomes_changed()
    except Exception:  # noqa: BLE001
        logger.debug("[HearingOutcomes] recogniser not told", exc_info=True)


def _kept_standing(standing: str) -> bool:
    from backend.voice import recognition_ledger
    found = recognition_ledger.policy()
    return found is not None and str(standing) in found["record_standings"]


# -- Tier A: a confirm-back answered -----------------------------------------------------------

#: The turns a confirm-back answered (Tier A's): never Tier B's. Insertion-ordered, bounded.
_ANSWERED: Dict[str, None] = {}


def confirm_settled(evidence: Optional[Evidence], state: str, instead: str = "",
                    *, combined: bool = False, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """A confirm-back about *evidence*'s hearing settled in *state* (``ghost_task``'s
    GRANTED / DENIED / EXPIRED); *instead*: what the user said they meant,
    with their no. The record kept, or None. NEVER raises."""
    try:
        from backend.core import ghost_task
        found = policy()
        if found is None or evidence is None or not _kept_standing(evidence.standing):
            return None
        if state == ghost_task.GRANTED:
            outcome = CONFIRMED_YES
            pairs = [_pair(s.heard, s.meant, s.start, s.end, evidence.junction) for s in evidence.spans]
            meant = evidence.reading
        elif state == ghost_task.DENIED:
            pairs = correction_in(instead, evidence)
            outcome = (REJECTED_WITH_CORRECTION if pairs else
                       REJECTED_COMBINED_AMBIGUOUS if combined else REJECTED_NO)
            meant = " ".join(p["meant"] for p in pairs)
        elif state == ghost_task.EXPIRED:
            outcome, pairs, meant = EXPIRED_OR_UNRELATED, [], ""
        else:
            return None
        if evidence.turn:
            _ANSWERED[evidence.turn] = None
            while len(_ANSWERED) > found["max_records"]:          # only the latest turns can be next to one
                _ANSWERED.pop(next(iter(_ANSWERED)))
        entry = _entry(outcome, evidence, meant=meant, pairs=pairs, now=time.time() if now is None else now,
                       found=found)
        _keep(entry)
        return entry
    except Exception:  # noqa: BLE001
        logger.debug("[HearingOutcomes] confirm outcome not kept", exc_info=True)
        return None


# -- Tier B: the next turn said it again --------------------------------------------------------

@dataclass(frozen=True)
class TurnSeen:
    evidence: Evidence
    began_at: float
    ended_at: float
    unsure: bool
    fulfilled: Optional[bool]
    cut_reply: bool


@dataclass
class _Last:
    turn: Optional[TurnSeen] = None


_LAST = _Last()


def turn_seen(seen: TurnSeen, *, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """An owner's turn ended (*seen*): judged against the one before it, and
    kept as the one the next is judged against. The implicit correction
    kept, or None. NEVER raises."""
    try:
        from backend.core.spoken_names import words_alike
        found = policy()
        if found is None or not _kept_standing(seen.evidence.standing):
            return None
        prev, _LAST.turn = _LAST.turn, seen
        if prev is None or prev.evidence.turn in _ANSWERED or seen.evidence.turn in _ANSWERED:
            return None
        if not (prev.unsure or prev.fulfilled is False):
            return None
        gap = seen.began_at - prev.ended_at
        if not 0.0 <= gap <= found["implicit_gap_s"]:
            return None
        before, after = prev.evidence.heard.strip(), seen.evidence.heard.strip()
        if not before or not after or before.lower() == after.lower():
            return None
        bar = found["implicit_overlap_min_after_cut"] if seen.cut_reply else found["implicit_overlap_min"]
        if words_alike(before, after) < bar:
            return None
        entry = _entry(IMPLICIT_CORRECTION, prev.evidence, meant=after,
                       pairs=aligned_pairs(before, after, prev.evidence.junction),
                       now=time.time() if now is None else now, found=found)
        # How sure the recogniser was of the re-utterance itself: an implicit
        # correction counts as evidence for what was meant only when it was
        # heard clearly (asr_context.corrected_phrases).
        heard_again = [float(s["confidence"]) for s in seen.evidence.lattice if "confidence" in s]
        entry["meant_confidence"] = round(min(heard_again), 4) if heard_again else None
        entry["meant_snr_band"] = snr_band(seen.evidence.snr_db, found["snr_band_edges_db"])
        _keep(entry)
        return entry
    except Exception:  # noqa: BLE001
        logger.debug("[HearingOutcomes] turn not judged", exc_info=True)
        return None


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()
    _ANSWERED.clear()
    _LAST.turn = None


__all__ = ["CONFIRMED_YES", "EXPIRED_OR_UNRELATED", "Evidence", "IMPLICIT_CORRECTION", "MERGE", "REJECTED_NO",
           "REJECTED_COMBINED_AMBIGUOUS", "REJECTED_WITH_CORRECTION", "SESSION", "SPLIT", "SUBSTITUTION", "Span", "TIER_A", "TurnSeen",
           "aligned_pairs", "confirm_settled", "correction_in", "evidence_of", "ledger_path", "mic_profile",
           "policy", "records", "reset_for_tests", "snr_band", "turn_seen"]
