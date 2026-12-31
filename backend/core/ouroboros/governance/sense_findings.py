"""sense_findings - a sense's systematic findings on the event spine, each under its own ``f-N``.

A sense pass (``sense_sensor``) ends with its clusters: what recurs. This says
them where people and the cockpit read (cockpit spec 18.1 step 5):

* ``finding.opened`` once, when a finding is first seen to hold, under the
  sense's own name, with the turns (``v-N``) that formed it as its refs;
* ``finding.closed`` once, when it stopped: ``quiet_runs`` finished runs of
  JARVIS passed without it, or nothing of it is left in the ledger.

What is open is kept in one private file, so a finding has ONE number for as
long as it is open, also across restarts of O+V. A finding that came back
after it closed is a new one, with a new number.

A finding whose own runs are all long past never opens: the ledger still holds
it, but it is not news. At most ``open_max`` per sense are open at once, the
heaviest first; the rest wait until one closes, so a first pass over a full
ledger does not bury the cockpit.

"Runs passed without it" is counted from the runs the sense's own ledger
names; the newest may still be going and does not count. A finding whose runs
that ledger does not name (a microphone's stale calibration) is never judged
quiet: it closes when the sense no longer reports it.

Structure only: the sentence is the sense's own ``describe``, which holds no
word of the user's that is not public. Nothing here proposes or decides.

:func:`note` BLOCKS (a file lock); the engine calls it off the loop.
:func:`ref_of` reads memory alone. Neither raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import logging
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger("Ouroboros.SenseFindings")

SCHEMA = "sense_findings.1"
FILENAME = "sense_findings.json"
OPENED, CLOSED = "finding.opened", "finding.closed"

#: The fields a sense's ledger names its turn in (``turn_spine.stamp``).
_TURN_FIELDS = ("turn_ref", "ref", "turn")

_SAID: Set[str] = set()
_lock = threading.Lock()
#: ``(sense, fingerprint)`` -> ``f-N``, as the last pass left them.
_refs: Dict[Tuple[str, str], str] = {}


@dataclass(frozen=True)
class Limits:
    """``senses.findings``."""

    open_max: int
    quiet_runs: int
    refs_max: int


def limits() -> Optional[Limits]:
    """The policy, validated; None (said once) when it does not hold: nothing is said."""
    try:
        from backend.core import policy_file
        raw = policy_file.section("senses")["findings"]
        values = [raw[name] for name in ("open_max", "quiet_runs", "refs_max")]
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 1 for v in values):
            raise ValueError("whole numbers of one or more")
        return Limits(*values)
    except Exception as exc:  # noqa: BLE001
        if "limits" not in _SAID:
            _SAID.add("limits")
            logger.warning("[SenseFindings] senses.findings does not hold (%s: %s): no finding is put on the spine",
                           type(exc).__name__, exc)
        return None


def record_path() -> Path:
    return _sd.get().data_dir / "ouroboros" / FILENAME


def ref_of(sense_id: Any, fingerprint: Any) -> Optional[str]:
    """The ``f-N`` of the open finding *fingerprint* of *sense_id*, or None. Reads no file."""
    with _lock:
        return _refs.get((str(sense_id), str(fingerprint)))


# ------------------------------------------------------------------ what a pass shows
def _runs(records: Iterable[Any]) -> List[str]:
    """The runs *records* name, in the ledger's order (the last may still be going)."""
    return [s for s in dict.fromkeys(str(r.get("session") or "") for r in records if isinstance(r, Mapping)) if s]


def _is_quiet(sessions: Iterable[Any], runs: Sequence[str], quiet_runs: int) -> bool:
    """Whether *quiet_runs* finished runs passed since the last of *sessions*.
    Never for sessions the ledger does not name."""
    seen = {str(s) for s in sessions}
    last = max((i for i, run in enumerate(runs) if run in seen), default=None)
    return last is not None and len(runs) - 1 - (last + 1) >= quiet_runs


def turns_of(cluster: Any, most: int) -> List[str]:
    """The newest *most* turns the finding's records name, oldest first."""
    from backend.core import turn_spine
    named = [r[f] for r in cluster.records if isinstance(r, Mapping)
             for f in _TURN_FIELDS if turn_spine.is_ref(r.get(f))]
    return list(dict.fromkeys(reversed(named)))[:most][::-1]


def _entries(held: Any) -> Dict[str, Dict[str, Any]]:
    found = held.get("open") if isinstance(held, Mapping) and held.get("schema") == SCHEMA else None
    return {str(k): dict(v) for k, v in (found or {}).items()
            if isinstance(v, Mapping) and all(isinstance(v.get(f), str) for f in ("sense", "fingerprint", "id", "say"))}


def _sentence(sense: Any, cluster: Any) -> str:
    """The sense's own line, without its name in front: the event carries that."""
    said = str(sense.describe(cluster))
    return said[len(sense.name) + 1:].strip() if said.startswith(f"{sense.name}:") else said


# ------------------------------------------------------------------ one pass
@dataclass
class _Pass:
    """One sense's pass, against what is open."""

    sense: Any
    holding: List[Any]                              # its findings that are not quiet, heaviest first
    seen: Dict[str, Set[Any]]                       # fingerprint -> the runs it was in, however rare
    runs: List[str]
    limits: Limits
    now: float
    opened: List[Tuple[Dict[str, Any], Any]]
    closed: List[Dict[str, Any]]

    def _gone(self, fingerprint: str) -> bool:
        return fingerprint not in self.seen or _is_quiet(self.seen[fingerprint], self.runs, self.limits.quiet_runs)

    def merged(self, held: Any) -> Dict[str, Any]:
        """What is open after this pass (runs under the file's lock)."""
        kept = _entries(held)
        mine = {e["fingerprint"]: key for key, e in kept.items() if e["sense"] == self.sense.name}
        for fingerprint, key in list(mine.items()):
            if self._gone(fingerprint):
                self.closed.append(kept.pop(key))
                del mine[fingerprint]
        for cluster in self.holding:
            if len(mine) >= self.limits.open_max:
                break
            if cluster.fingerprint not in mine:
                entry = self._new(cluster)
                if entry is None:
                    break
                mine[cluster.fingerprint] = key = f"{self.sense.name}:{cluster.fingerprint}"
                kept[key] = entry
        return {"schema": SCHEMA, "open": kept}

    def _new(self, cluster: Any) -> Optional[Dict[str, Any]]:
        from backend.core import event_spine
        ref = event_spine.new_id("finding")
        if ref is None:
            return None
        entry = {"sense": self.sense.name, "fingerprint": cluster.fingerprint, "id": ref,
                 "say": _sentence(self.sense, cluster), "at": self.now}
        self.opened.append((entry, cluster))
        return entry

    def say(self) -> None:
        """What changed, on the spine: closings first."""
        from backend.core import event_spine
        for entry in self.closed:
            event_spine.publish(CLOSED, f"no longer seen: {entry['say']}", id=entry["id"], who=entry["sense"],
                                data={"fingerprint": entry["fingerprint"]})
        for entry, cluster in self.opened:
            event_spine.publish(OPENED, entry["say"], id=entry["id"], who=entry["sense"],
                                refs=turns_of(cluster, self.limits.refs_max),
                                data={"fingerprint": entry["fingerprint"], "recurrence": cluster.recurrence,
                                      "sessions": len(cluster.sessions)})


def _pass(sense: Any, clusters: Sequence[Any], records: Sequence[Any], found: Mapping[str, Any], asked: Limits) -> _Pass:
    runs = _runs(records)
    every = sense.clusters(records, {**found, "min_sessions": 1, "min_recurrence": 1})
    holding = {c.fingerprint: c for c in reversed(clusters) if not _is_quiet(c.sessions, runs, asked.quiet_runs)}
    return _Pass(sense=sense, holding=list(holding.values())[::-1], seen={c.fingerprint: c.sessions for c in every},
                 runs=runs, limits=asked, now=time.time(), opened=[], closed=[])


def note(sense: Any, clusters: Sequence[Any], records: Sequence[Any], found: Mapping[str, Any]) -> int:
    """Say what *sense*'s pass opened and closed; how many of its findings are
    open now (0 when nothing could be said). Blocking. NEVER raises."""
    try:
        from backend.core import event_spine
        asked = limits()
        if asked is None or event_spine.spine() is None:
            return 0
        this = _pass(sense, clusters, records, found, asked)
        # Written before it is said: a finding is never announced under a number that was not kept.
        kept = _entries(_sd.atomic_update_json(record_path(), this.merged))
        with _lock:
            _refs.clear()
            _refs.update({(e["sense"], e["fingerprint"]): e["id"] for e in kept.values()})
        this.say()
        return sum(1 for e in kept.values() if e["sense"] == sense.name)
    except Exception as exc:  # noqa: BLE001 -- a finding not said never costs the sense its pass
        logger.warning("[SenseFindings] %s: its findings were not said (%s: %s)",
                       getattr(sense, "name", "?"), type(exc).__name__, exc)
        return 0


__all__ = ["CLOSED", "FILENAME", "Limits", "OPENED", "SCHEMA", "limits", "note", "record_path", "ref_of", "turns_of"]
