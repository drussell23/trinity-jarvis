"""What happened while no cockpit was attached (cockpit spec sections 4.1 and 5).

The journal of the event spine already holds every landing, undo and wait, so
nothing is recorded twice: the absence is only a position in that journal and a
time. :func:`summary` reads the events after the position. An operation is
counted once, by how it stands at the end: one that landed and was undone in
the same absence is undone, not landed.

:class:`AwayWatch` notices the absence: the attention ledger says how many
terminals are attached. The last absence is kept in one small file, so it
outlives a restart of O+V and ``/away`` can list it again. An absence shorter
than ``cockpit.away.min_s`` is a dropped connection, not an absence.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

logger = logging.getLogger("Ouroboros.CockpitAway")

LANDED, HELD, UNDONE = "landed", "held", "undone"


@dataclass(frozen=True)
class Item:
    """One operation's end during the absence: its ``o-N``, how it stands, its own words."""

    ref: str
    kind: str
    say: str = ""


@dataclass(frozen=True)
class Away:
    """The absence, told: how long, each operation that ended, and whether part of it was lost."""

    seconds: float = 0.0
    items: Tuple[Item, ...] = ()
    spent_usd: Optional[float] = None   # None: O+V restarted meanwhile, so it is not known
    lost: int = 0                       # events the journal had already let go: the counts are a least

    def count(self, kind: str) -> int:
        return sum(1 for item in self.items if item.kind == kind)


def _kind(event: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """How the operation of *event* stands after it; "" when it says nothing of that."""
    if event.get("kind") == "op.undone":
        return UNDONE
    if event.get("kind") == "op.completed" and data.get("outcome") == "landed":
        return HELD if data.get("held_for_restart") is True else LANDED
    return ""


def summary(events: Iterable[Mapping[str, Any]], *, left_at: float, now: float, lost: int = 0) -> Away:
    """The absence from *left_at* to *now*, from the *events* the journal kept of it."""
    said: Dict[str, str] = {}
    ends: Dict[str, str] = {}
    for event in events:
        ref = str(event.get("id") or "")
        data = event.get("data")
        if event.get("kind") == "op.started":
            said[ref] = " ".join(str(event.get("say") or "").split())
        kind = _kind(event, data if isinstance(data, Mapping) else {})
        if ref and kind:
            ends.pop(ref, None)         # its place is where it last changed
            ends[ref] = kind
    items: List[Item] = [Item(ref, kind, said.get(ref, "")) for ref, kind in ends.items()]
    return Away(seconds=max(0.0, now - left_at), items=tuple(items), lost=max(0, int(lost)))


def _changes(count: int) -> str:
    return f"{count} change{'' if count == 1 else 's'}"


def sentence(away: Away, needs_you: int = 0) -> str:
    """What the transcript says on return; "" when there is nothing to tell."""
    from backend.core.ouroboros.ui.cockpit_blocks import duration, usd
    done = [f"{verb} {_changes(away.count(kind))}" for kind, verb in
            ((LANDED, "landed"), (HELD, "held"), (UNDONE, "undid")) if away.count(kind)]
    if needs_you > 0:
        done.append(f"need you for {needs_you}")
    if not done:
        return ""
    told = done[0] if len(done) == 1 else f"{', '.join(done[:-1])} and {done[-1]}"
    spent = f" Spent {usd(away.spent_usd)}." if away.spent_usd else ""
    missed = " Part of the journal was gone, so there may be more." if away.lost else ""
    return f"While you were away ({duration(away.seconds)}) I {told}.{spent}{missed} /away for the list."


# -- the absence itself ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Absence:
    """From where in the journal, and when, to where and when (``None``: still away)."""

    left_after: int
    left_at: float
    back_after: Optional[int] = None
    back_at: Optional[float] = None


def state_path() -> Path:
    from backend.core import state_dirs
    return state_dirs.get().data_dir / "ouroboros" / "cockpit_away.json"


def last_absence(path: Optional[Path] = None) -> Optional[Absence]:
    """The absence on file; None when there is none, or it cannot be read. BLOCKS."""
    try:
        raw = json.loads((path or state_path()).read_text(encoding="utf-8"))
        back = raw["back_after"], raw["back_at"]
        return Absence(int(raw["left_after"]), float(raw["left_at"]),
                       None if back[0] is None else int(back[0]), None if back[1] is None else float(back[1]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _keep(absence: Absence, path: Optional[Path]) -> None:
    from backend.core import state_dirs
    from backend.core.ouroboros.governance import durable_io
    path = path or state_path()
    state_dirs.private_dir(path.parent)
    durable_io.atomic_write_text(path, json.dumps(asdict(absence)))


def journal_position() -> int:
    from backend.core import event_spine
    s = event_spine.settings()
    return event_spine.Ring(event_spine.directory(), s).last_seq() if s is not None else 0


def told_of(absence: Absence, now: float) -> Away:
    """What the journal kept of *absence*. BLOCKS."""
    from backend.core import event_spine
    events: List[Mapping[str, Any]] = []
    after, lost = absence.left_after, 0
    while absence.back_after is None or after < absence.back_after:
        batch = event_spine.read(after)
        lost += batch.lost
        if batch.after <= after:
            break
        after = batch.after
        events += [e for e in batch.events if absence.back_after is None or e.get("seq", 0) <= absence.back_after]
    end = now if absence.back_at is None else absence.back_at
    return summary(events, left_at=absence.left_at, now=end, lost=lost)


class AwayWatch:
    """Told how many terminals are attached; answers with the absence on return."""

    def __init__(self, min_s: float, *, path: Optional[Path] = None,
                 position: Callable[[], int] = journal_position,
                 tell: Callable[[Absence, float], Away] = told_of) -> None:
        self._min_s, self._path, self._position, self._tell = float(min_s), path, position, tell
        self._open: Optional[Absence] = None
        self._spent_at_leave: Optional[float] = None
        self._attended: Optional[bool] = None       # None: not told yet

    def _leave(self, now: float, spent: Optional[float]) -> None:
        kept = last_absence(self._path) if self._attended is None else None
        if kept is not None and kept.back_at is None:
            self._open = kept                       # it began before this process did
            return
        self._open, self._spent_at_leave = Absence(self._position(), now), spent
        _keep(self._open, self._path)

    def _return(self, now: float, spent: Optional[float]) -> Optional[Away]:
        kept = self._open if self._attended is False else last_absence(self._path)
        self._open = None
        if kept is None or kept.back_at is not None:
            return None
        ended = replace(kept, back_after=self._position(), back_at=now)
        _keep(ended, self._path)
        before, self._spent_at_leave = self._spent_at_leave, None
        if now - kept.left_at < self._min_s:
            return None
        known = before is not None and spent is not None
        return replace(self._tell(ended, now), spent_usd=max(0.0, spent - before) if known else None)

    def see(self, attached: int, now: float, spent: Optional[float] = None) -> Optional[Away]:
        """*attached* terminals at *now*, *spent* dollars so far. The absence,
        once, when someone is back; None otherwise. BLOCKS; NEVER raises."""
        attended = attached > 0
        if attended is self._attended:
            return None
        away = None
        try:
            away = self._return(now, spent) if attended else self._leave(now, spent)
        except Exception:  # noqa: BLE001 -- the cockpit goes on without it
            logger.warning("[cockpit] the time away was not kept", exc_info=True)
        self._attended = attended
        return away


__all__ = ["Absence", "Away", "AwayWatch", "HELD", "Item", "LANDED", "UNDONE", "journal_position", "last_absence",
           "sentence", "state_path", "summary", "told_of"]
