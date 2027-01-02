"""``/export`` -- what the event spine still holds, as one redacted markdown file.

  /export        write every kept event, oldest first and grouped by operation
                 (``o-N``), to a new private file in the state folder's
                 ``exports`` directory, and say where
  /export help   this text

The file says what happened as ``/replay`` says it: when (UTC), the kind of
event, who said it and the sentence (``event_spine.log_line``). An
operation's section opens with what the cockpit's view model makes of its
events (``cockpit_view_model.fold``): who started it, what for, and how it
ended (``cockpit_blocks.outcome_text``). Events the ring no longer keeps are
counted in the file, never passed over.

Every sentence, and then every finished line, goes through the project's one
redactor (``backend.core.redaction.egress_redactor``, the spoken tier
included) before a byte is written. When the redactor cannot be loaded,
raises, or drops a text, nothing is written and the reply says so.

Not in the file: a turn's words and thinking text (the spine never carries
them) and an event's ``data`` (only what the view model reads of it to word
an outcome).

It reads the ring (``backend.core.event_spine``): it starts nothing, follows
nothing, and changes nothing but the one file it writes.
"""
from __future__ import annotations

import asyncio
import dataclasses
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

__verb_help__ = {
    "export": "write what the event spine still holds to one redacted markdown file",
}

_HELP = (
    "/export -- what the event spine still holds, as one redacted markdown file\n"
    "\n"
    "  /export        write every kept event, oldest first and grouped by operation,\n"
    "                 to a new private file in the state folder's exports directory\n"
    "  /export help   this text\n"
    "\n"
    "Every line goes through the redactor first; when it cannot run, nothing is written.\n"
    "The ring is only read: nothing is started and nothing is followed.\n"
)

#: Where an export goes under the state resolver's data folder, and how its
#: file is named around its time.
FOLDER = "exports"
PREFIX = "ov-export-"
SUFFIX = ".md"
#: A file's time in its name (UTC, so names sort by when), and in a line.
_NAME_TIME = "%Y%m%dT%H%M%SZ"
_LINE_TIME = "%Y-%m-%d %H:%M:%SZ"
#: Only its owner reads an export (what ``state_dirs.private_file`` makes).
_PRIVATE = 0o600
_SEP = " · "
_UNKNOWN = "-"

_Event = Mapping[str, Any]


@dataclass(frozen=True)
class ExportDispatchResult:
    ok: bool
    text: str
    matched: bool = True


class _Unscrubbed(Exception):
    """A text the redactor could not scrub: nothing may be written."""


class _Scrubber:
    """The redactor as the export uses it: text in, scrubbed text out (one
    line), its redactions counted. Fails closed: :class:`_Unscrubbed` when
    the redactor raises, drops the text or gives back what is not text."""

    def __init__(self, redact: Callable[[str], Tuple[Any, Any]]) -> None:
        self._redact, self.redactions = redact, 0

    def __call__(self, text: str) -> str:
        try:
            clean, report = self._redact(text)
        except Exception as exc:  # noqa: BLE001 -- fail closed
            raise _Unscrubbed(type(exc).__name__) from None
        if getattr(report, "dropped", True) or not isinstance(clean, str):
            raise _Unscrubbed("dropped")
        self.redactions += int(getattr(report, "redactions", 0) or 0)
        return " ".join(clean.splitlines())


def _load_redactor() -> Optional[Callable[[str], Tuple[Any, Any]]]:
    """The project's one redactor, reading text as something said (the
    spoken tier too, which fails closed); None when it cannot be loaded."""
    try:
        from backend.core.redaction.egress_redactor import redact_text
    except Exception:  # noqa: BLE001 -- no redactor is no export
        return None
    return lambda text: redact_text(text, spoken=True)


def _matches(line: str) -> bool:
    words = str(line or "").split()
    return bool(words) and words[0].lower() in ("/export", "export")


def _one_line(text: Any) -> str:
    return " ".join(str("" if text is None else text).split())


def _count(n: int, what: str) -> str:
    return f"{n} {what}" + ("" if n == 1 else "s")


def _when(at: Any, form: str = _LINE_TIME) -> str:
    """*at* (seconds since the epoch) as a UTC time; a dash when it is not one."""
    try:
        return time.strftime(form, time.gmtime(float(at)))
    except (TypeError, ValueError, OverflowError, OSError):
        return _UNKNOWN


# -- reading --------------------------------------------------------------------------------------------

def _this_ring() -> Any:
    """This machine's ring, to read; None when the policy's ``event_spine``
    section does not hold. Starts nothing."""
    from backend.core import event_spine
    found = event_spine.settings()
    return event_spine.Ring(event_spine.directory(), found) if found is not None else None


def _kept(ring: Any) -> Tuple[List[_Event], int]:
    """Every event *ring* holds now, oldest first, and how many numbers up to
    them it could not give. It stops at the newest number there was when it
    began, so a stream still being written is never followed."""
    last = int(ring.last_seq())
    events: List[_Event] = []
    after = lost = 0
    while after < last:
        batch = ring.read(after)
        lost += int(batch.lost)
        events.extend(batch.events)
        if batch.after <= after:
            break
        after = batch.after
    return events, lost


# -- the document ---------------------------------------------------------------------------------------

def _op_of(event: _Event, spine: Any) -> str:
    """The operation *event* is about: its own identifier, else the first it
    refers to; '' when it is about none."""
    prefix = spine.ID_PREFIX["op"] + "-"
    refs = event.get("refs")
    for ref in (event.get("id"), *(refs if isinstance(refs, (list, tuple)) else ())):
        if spine.is_id(ref) and ref.startswith(prefix):
            return ref
    return ""


def _sections(events: Sequence[_Event], spine: Any) -> Tuple[Dict[str, List[_Event]], List[_Event]]:
    """*events* by the operation each is about (operations in the order they
    first appear), and those about none."""
    by_op: Dict[str, List[_Event]] = {}
    rest: List[_Event] = []
    for event in events:
        ref = _op_of(event, spine)
        (by_op.setdefault(ref, []) if ref else rest).append(event)
    return by_op, rest


def _ops(events: Sequence[_Event]) -> Any:
    """The cockpit's view model of *events*: every operation's life, none let go."""
    from backend.core.ouroboros.ui import cockpit_view_model as vmm
    return vmm.fold(vmm.CockpitViewModel(max_entries=max(1, len(events))), events)


def _event_line(event: _Event, spine: Any, scrub: _Scrubber) -> str:
    """One event: when, its kind, who, and the sentence as the supervisor's
    log words it (the identifier, the words, what else it refers to). The
    words are scrubbed on their own first, as a line of a log would be."""
    refs = event.get("refs")
    said = spine.log_line({"who": "", "id": _one_line(event.get("id")), "say": scrub(_one_line(event.get("say"))),
                           "refs": [r for r in refs if isinstance(r, str)] if isinstance(refs, (list, tuple)) else []})
    return _SEP.join([_when(event.get("at")), _one_line(event.get("kind")) or _UNKNOWN,
                      _one_line(event.get("who")) or _UNKNOWN, said.strip()])


def _op_head(ref: str, op: Any, scrub: _Scrubber) -> List[str]:
    """What the view model makes of one operation's events: who started it,
    what for, and how it ended."""
    from backend.core.ouroboros.ui import cockpit_blocks
    if op is None:
        return [f"{ref}{_SEP}none of its own events is among those kept"]
    op = dataclasses.replace(op, say=scrub(op.say), reason=scrub(op.reason), cause=scrub(op.cause),
                             undone_why=scrub(op.undone_why))
    said = _SEP.join(part for part in (ref, op.who, op.say) if part)
    if op.live:
        return [said, "outcome: no ending among the kept events"]
    undone = f"{_SEP}later undone — {op.undone_why}" if op.undone_why else ""
    why = f"{_SEP}{cockpit_blocks.reason_text(op)}" if cockpit_blocks.gave_up(op) or op.outcome == "vetoed" else ""
    return [said, "outcome: " + cockpit_blocks.outcome_text(op) + why + undone]


def _summary(events: Sequence[_Event], lost: int, now: float) -> List[str]:
    first, last = events[0].get("seq"), events[-1].get("seq")
    lines = [f"- written {_when(now)}; times are UTC",
             f"- {_count(len(events), 'event')}, numbered {first} to {last}, oldest first in each section"]
    if lost:
        lines.append(f"- {_count(lost, 'event')} not shown: the spine no longer keeps them, "
                     "or their lines could not be read")
    return lines + ["- every line went through the redactor before it was written"]


def _fenced(lines: Sequence[str]) -> List[str]:
    """*lines* as text a markdown reader shows as it is. Each begins with a
    time, an identifier or a fixed word, so none can close the fence."""
    return ["```text", *lines, "```", ""]


def _document(events: Sequence[_Event], lost: int, now: float, scrub: _Scrubber) -> List[str]:
    """The export's lines: what is and is not shown, a section per operation, then the rest."""
    from backend.core import event_spine as spine
    vm = _ops(events)
    by_op, rest = _sections(events, spine)
    lines = ["# O+V event export", "", *_summary(events, lost, now), ""]
    for ref, about in by_op.items():
        body = _op_head(ref, vm.op(ref), scrub) + [_event_line(e, spine, scrub) for e in about]
        lines += [f"## {ref}", "", *_fenced(body)]
    if rest:
        lines += ["## Events about no operation", "", *_fenced([_event_line(e, spine, scrub) for e in rest])]
    return lines


# -- writing --------------------------------------------------------------------------------------------

def _folder(folder: Optional[Path]) -> Path:
    """Where the file goes, made private if missing: *folder*, or the state
    resolver's ``<data>/exports`` (made 0700 and checked by it)."""
    from backend.core import state_dirs
    if folder is None:
        return state_dirs.get().ensure("data", FOLDER)
    return state_dirs.private_dir(Path(folder))


def _reserved(folder: Path, now: float) -> Path:
    """A new, empty, private file in *folder* named for *now*. The create is
    exclusive, so an export never takes another's name: one made in the same
    second is numbered after it."""
    stamp, n = _when(now, _NAME_TIME), 1
    while True:
        path = folder / f"{PREFIX}{stamp}{'' if n == 1 else '_' + str(n)}{SUFFIX}"
        try:
            os.close(os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, _PRIVATE))
            return path
        except FileExistsError:
            n += 1


def _written(folder: Path, now: float, text: str) -> Path:
    """*text* as a new private file in *folder*. Its name is taken first, then
    the whole text replaces it at once (a temporary file beside it, then
    ``os.replace``): a reader sees an empty file or the whole export, never a
    part. A write that fails leaves no file. BLOCKS."""
    from backend.core.ouroboros.governance import durable_io
    path = _reserved(folder, now)
    try:
        durable_io.atomic_write_text(path, text)
    except BaseException:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise
    return path


def _refused(why: str) -> ExportDispatchResult:
    return ExportDispatchResult(False, f"  /export: {why}; nothing was written")


def _reply(path: Path, events: int, lost: int, redactions: int) -> str:
    notes = [f"{lost} not shown" if lost else "", _count(redactions, "redaction") if redactions else ""]
    extra = ", ".join(note for note in notes if note)
    return f"  /export: wrote {_count(events, 'event')} to {path}" + (f" ({extra})" if extra else "")


def _export(ring: Any, folder: Optional[Path], now: float) -> ExportDispatchResult:
    redact = _load_redactor()
    if redact is None:
        return _refused("the redactor could not be loaded")
    if ring is None:
        return _refused("the policy's event_spine section does not hold, so there is no ring to read")
    events, lost = _kept(ring)
    if not events:
        gone = f" ({_count(lost, 'event')} no longer kept)" if lost else ""
        return ExportDispatchResult(True, f"  /export: the event spine holds no events{gone}; nothing was written")
    scrub = _Scrubber(redact)
    try:
        lines = [scrub(line) for line in _document(events, lost, now, scrub)]
    except _Unscrubbed:
        return _refused("the redactor could not scrub every line")
    path = _written(_folder(folder), now, "\n".join(lines).rstrip("\n") + "\n")
    return ExportDispatchResult(True, _reply(path, len(events), lost, scrub.redactions))


def write_export(ring: Any = None, folder: Optional[Path] = None, *,
                 clock: Callable[[], float] = time.time) -> ExportDispatchResult:
    """Write what *ring* still holds to one new markdown file in *folder* and
    say where. By default this machine's ring and the state resolver's
    ``exports`` folder, which is made only when there is a file to write.
    BLOCKS (the ring's files, the redactor, the write): never on the event
    loop. NEVER raises: what failed is said, and no file is left."""
    try:
        return _export(ring if ring is not None else _this_ring(), folder, float(clock()))
    except Exception as exc:  # noqa: BLE001 -- a verb answers, it does not raise
        return _refused(f"the export failed ({type(exc).__name__})")


async def dispatch_export_command(line: str) -> ExportDispatchResult:
    """Write what the event spine still holds to one redacted markdown file.

    ``/export`` writes the file and says where; ``/export help`` says what it
    does. The reading, the redactor and the write run on a worker thread.
    NEVER raises."""
    if not _matches(line):
        return ExportDispatchResult(False, "", matched=False)
    args = str(line).split()[1:]
    if args and args[0].lower() in ("help", "?"):
        return ExportDispatchResult(True, _HELP)
    if args:
        return ExportDispatchResult(False, "  usage: /export | /export help")
    return await asyncio.to_thread(write_export)


__all__ = ["ExportDispatchResult", "FOLDER", "PREFIX", "SUFFIX", "dispatch_export_command", "write_export"]
