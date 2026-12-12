"""onset_record - how often the barge-in onset's "not the owner" was wrong.

The speaker match on a barge-in's onset hears a fraction of a second of the
echo-cancelled tap. 2026-11-30 (supervisor-20261130-082521.log): it said
"not the owner" 42 times, and 38 of those onsets became turns the owner's
full-length voice verified. Each such verdict could act:

* in ``enforce`` mode it drops the speech as a turn (``BargeInVerdict.drop_turn``);
* on an onset JARVIS had paused for, it resumes him over the owner
  (``VoiceLoop._answer_pending``);
* it tells the daemon the speaker was someone else, and the daemon then
  learns the windows it measured meanwhile as echo -- the owner's voice
  taught as Daniel's.

So the onset's rejection counts only where its OWN record shows it is right:
for each microphone channel, every onset the match measured as rejected is
paired with what the turn's full check concluded (verified owner, or
confirmed rejected), and the share that were the owner is held to the
owner-refused cap of the onset's calibration level by its 95 % upper bound
-- the same judgement, and the same cap, as the biometric readiness report
(``biometric_readiness.rate_against_cap``, ``voiceprint_calibration.max_frr``).
Until the record shows it, a rejection is advisory: the verdict says so and
nothing acts on it.

The record is the owner's own state (``voiceprint_dir()/onset_record.json``,
0600, replaced atomically); it holds counts only, never audio or scores.
Every function NEVER raises; reads and writes of the file run off the event
loop.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

NAME = "onset_record.json"
SCHEMA = "onset_record.1"

#: What the turn's full check concluded, when it concluded anything.
OWNER = "owner"
NOT_OWNER = "not_owner"


@dataclass(frozen=True)
class Tally:
    """One channel's record: onsets measured as rejected, and of those how
    many the full check found to be the owner; the same for onsets measured
    as the owner (reported, not yet acted on)."""
    rejected: int = 0
    rejected_owner: int = 0
    accepted: int = 0
    accepted_not_owner: int = 0

    def as_dict(self) -> Dict[str, int]:
        return {"rejected": self.rejected, "rejected_owner": self.rejected_owner,
                "accepted": self.accepted, "accepted_not_owner": self.accepted_not_owner}


@dataclass(frozen=True)
class Standing:
    """Whether a channel's onset rejections may act, and why (a sentence)."""
    decisive: bool
    said: str


_lock = threading.Lock()
_tallies: Optional[Dict[str, Tally]] = None
_where: Optional[Path] = None


def path() -> Path:
    from backend.voice_unlock.voiceprint_ledger import voiceprint_dir
    return voiceprint_dir() / NAME


def _load(where: Path) -> Dict[str, Tally]:
    try:
        raw = json.loads(where.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except Exception:  # noqa: BLE001 -- an unreadable record is an empty one, and says so
        logger.warning("[OnsetRecord] %s unreadable: starting a new record", where, exc_info=True)
        return {}
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        logger.warning("[OnsetRecord] %s is not %s: starting a new record", where, SCHEMA)
        return {}
    out: Dict[str, Tally] = {}
    for channel, counts in dict(raw.get("channels") or {}).items():
        try:
            out[str(channel)] = Tally(**{k: max(0, int(v)) for k, v in dict(counts).items()
                                         if k in Tally.__dataclass_fields__})
        except Exception:  # noqa: BLE001
            continue
    return out


def _tallies_now(where: Optional[Path] = None) -> Dict[str, Tally]:
    """The record, read once per location (blocking: call off the loop)."""
    global _tallies, _where
    target = where or path()
    with _lock:
        if _tallies is None or _where != target:
            _tallies, _where = _load(target), target
        return dict(_tallies)


def tally(channel: str, *, where: Optional[Path] = None) -> Tally:
    """*channel*'s record (blocking: call off the loop)."""
    return _tallies_now(where).get(channel, Tally())


def observe(channel: str, measured: Optional[bool], concluded: Optional[str], *,
            where: Optional[Path] = None) -> Optional[Tally]:
    """Pair one onset's measured verdict (True owner / False not / None
    undecided) with what the turn's full check concluded (OWNER /
    NOT_OWNER / None: nothing decisive), and keep it. Only a decided pair
    is a piece of evidence. Returns the channel's new tally, or None when
    nothing was kept. Blocking (writes): call off the loop."""
    if not channel or measured is None or concluded not in (OWNER, NOT_OWNER):
        return None
    global _tallies, _where
    target = where or path()
    try:
        with _lock:
            if _tallies is None or _where != target:
                _tallies, _where = _load(target), target
            t = _tallies.get(channel, Tally())
            if measured is False:
                t = Tally(t.rejected + 1, t.rejected_owner + (concluded == OWNER), t.accepted,
                          t.accepted_not_owner)
            else:
                t = Tally(t.rejected, t.rejected_owner, t.accepted + 1,
                          t.accepted_not_owner + (concluded == NOT_OWNER))
            _tallies[channel] = t
            snapshot = {c: v.as_dict() for c, v in _tallies.items()}
        from backend.core.kernel_runtime_identity import write_private_json
        target.parent.mkdir(parents=True, exist_ok=True)
        write_private_json(target, {"schema": SCHEMA, "channels": snapshot})
        return t
    except Exception:  # noqa: BLE001 -- an unkept pair costs evidence, never a turn
        logger.warning("[OnsetRecord] onset not kept for %s", channel, exc_info=True)
        return None


def rejection_standing(channel: str, level: str, *, where: Optional[Path] = None) -> Standing:
    """May *channel*'s onset rejections act, at calibration *level*? Only
    when the share of them that were the owner is shown, by its 95 % upper
    bound, to be inside that level's owner-refused cap. Blocking: call off
    the loop."""
    try:
        from backend.voice_unlock import biometric_readiness as br
        from backend.voice_unlock import voiceprint_calibration as vc
        cap = vc.max_frr(level)
        t = tally(channel, where=where)
        if cap is None:
            return Standing(False, f"no owner-refused cap is set at {level} "
                                   f"(JARVIS_VOICE_MAX_FRR_{level.upper()}): onset rejections stay advisory")
        rate = t.rejected_owner / t.rejected if t.rejected else None
        c = br.rate_against_cap("onset rejections that were the owner", rate, t.rejected, cap,
                                "onset rejections checked against the full turn", "")
        if c is None:                                   # cannot happen with a cap; never decisive by accident
            return Standing(False, "not judged")
        return Standing(c.verdict == br.PASS, f"{c.verdict}: {c.detail}")
    except Exception as exc:  # noqa: BLE001 -- unknown is advisory
        return Standing(False, f"record unreadable ({type(exc).__name__}): advisory")


def status(*, where: Optional[Path] = None) -> Dict[str, Any]:
    """Every channel's record (blocking: call off the loop)."""
    return {c: t.as_dict() for c, t in _tallies_now(where).items()}


def forget_cache() -> None:
    """Testing seam: the next read goes to the file."""
    global _tallies, _where
    with _lock:
        _tallies, _where = None, None


def concluded_from(standing: Any) -> Optional[str]:
    """What a turn's full check (``voice_gate.Standing``) concluded about the owner."""
    value = str(getattr(standing, "value", standing) or "")
    return OWNER if value == "verified_owner" else NOT_OWNER if value == "confirmed_rejected" else None


__all__ = ["NAME", "NOT_OWNER", "OWNER", "SCHEMA", "Standing", "Tally", "concluded_from", "forget_cache", "observe",
           "path", "rejection_standing", "status", "tally"]
