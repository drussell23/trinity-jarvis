"""
policy_file - one section of ``brain_selection_policy.yaml``, read once per change.

The policy file is where every tunable of the assistant's model use lives.
Each reader of it parsed the whole file for itself; three more were about to
(``brain_hedge``, ``micro_ack``, ``turn_kind``), each on a live turn. Here
the file is parsed once and again only when it changes (its path, time and
size), and a reader asks for its section by name.

The one parse is made OFF the event loop: :func:`prewarm` at the kernel's
start, and :func:`follow` re-parses on a worker thread when the file changes
(the kernel says so: ``file_watch``), so a reader on the loop finds the new
copy ready. Several readers parsed the whole file on every call instead
(2026-11-25 13:16: ``voice_brain_lane.job_spec``, 2.04 s and 0.53 s of a
wedged loop at boot).

While the file is FOLLOWED, a lookup is a dictionary read and nothing else:
the follow is what says the file changed, so a reader has no need to look at
the disk. Each lookup used to resolve this module's path (a ``realpath``: one
``lstat`` per folder) and ``stat`` the file twice, on the loop -- under disk
pressure that wedged it for 1.27 s (2026-11-30 19:14:54, ``host_power.policy``
from the loop sentinel; the same frames in 34 stall dumps). Where nothing
follows the file (no kqueue, no running loop, the follow ended, or its last
re-parse failed), a lookup ``stat``s the file and parses it on change, as
before -- so a file that cannot be read is still said by its reader.

:func:`section` RAISES when the file cannot be read: what a missing policy
means is the reader's decision (hedging: off; a budget: refuse).
"""
from __future__ import annotations

import asyncio
import logging
import threading
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

_GUARD = threading.Lock()
_READ: Dict[str, Any] = {}

#: Where the policy file is, from this module's folder: beside O+V's
#: governance code, which reads it too. Named HERE, its one reader, so that a
#: reader outside O+V (the desktop engine, a consumer build) never imports O+V
#: to find it; O+V's own locator (``provider_topology._locate_policy_yaml``)
#: asks this one (reports/ferrari-pr2-audit-2026-11-25.md §4).
_LOCATION = ("ouroboros", "governance", "brain_selection_policy.yaml")

#: This module's folder, resolved once: a running process's code does not move.
_HERE = Path(__file__).resolve().parent


def location() -> Optional[Path]:
    """The policy file's path, or None when it is not where it lives."""
    candidate = _HERE.joinpath(*_LOCATION)
    return candidate if candidate.is_file() else None


def _whole() -> Dict[str, Any]:
    """The parsed file: as the follow last parsed it while it is followed
    (no disk access), else looked at now (:func:`_load`)."""
    with _GUARD:
        if _READ.get("followed") is not None:
            return _READ["whole"]
    return _load()


def _load() -> Dict[str, Any]:
    """The parsed file as it is on disk now: a ``stat``, and a parse when it changed."""
    import yaml

    path = location()
    if path is None:
        raise FileNotFoundError(f"the policy file is not at {_HERE.joinpath(*_LOCATION)}")
    seen = path.stat()
    stamp: Tuple[Any, ...] = (str(path), seen.st_mtime_ns, seen.st_size)
    with _GUARD:
        if _READ.get("stamp") == stamp:
            return _READ["whole"]
    # Parsed outside the lock: a reader never waits on another thread's parse
    # (the loop would wait with it). Two parses of one change are harmless.
    whole = dict(parse_strict(path.read_text(encoding="utf-8")) or {})
    with _GUARD:
        _READ["whole"], _READ["stamp"] = whole, stamp
        return whole


class DuplicatePolicyKeyError(ValueError):
    """A mapping in the policy names one key twice. YAML keeps the last and
    drops the first without a word: two PRs that each add a section of the
    same name would merge into a file where one of them silently vanished."""

    def __init__(self, key: Any, line: int, first_line: int) -> None:
        super().__init__(f"the policy names {key!r} twice: line {line}, first at line {first_line}")
        self.key, self.line, self.first_line = key, line, first_line


_MERGE_TAG = "tag:yaml.org,2002:merge"
_LOADERS: Dict[str, Any] = {}


def _strict_loader() -> Any:
    """libyaml's safe loader when PyYAML has it (26 ms for this file against
    265 ms, 2026-12-04: the kernel reads it before its heavy imports), else
    the pure one -- either refusing a key named twice in one mapping, at any
    depth. ``<<`` merges are YAML's own way to override and stay allowed."""
    if "strict" not in _LOADERS:
        import yaml

        class StrictLoader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # type: ignore[misc]
            def construct_mapping(self, node: Any, deep: bool = False) -> Any:
                _refuse_duplicates(self, node)
                return super().construct_mapping(node, deep=deep)

        _LOADERS["strict"] = StrictLoader
    return _LOADERS["strict"]


def _refuse_duplicates(loader: Any, node: Any) -> None:
    seen: Dict[Any, int] = {}
    for key_node, _ in node.value:
        if key_node.tag == _MERGE_TAG:
            continue
        key = loader.construct_object(key_node, deep=True)
        line = key_node.start_mark.line + 1
        try:
            if key in seen:
                raise DuplicatePolicyKeyError(key, line, seen[key])
            seen[key] = line
        except TypeError:
            continue                            # an unhashable key: the constructor refuses it


def parse_strict(text: str) -> Any:
    """*text* parsed safely; :class:`DuplicatePolicyKeyError` on a key named twice."""
    import yaml

    return yaml.load(text, Loader=_strict_loader())  # noqa: S506 -- a safe loader


def section(name: str) -> Dict[str, Any]:
    """A copy of the policy file's *name* section ({} when it has none)."""
    return dict(_whole().get(name) or {})


def sections() -> Dict[str, Any]:
    """A copy of the whole policy file, by section, for a reader that must
    see every section (one that looks for every model the file names)."""
    return dict(_whole())


def refresh() -> None:
    """Look at the file now (a ``stat``, and a parse when it changed), so the
    next lookup answers from it as it is on disk -- for a reader that was told
    the file changed and must not answer from the copy the follow has yet to
    re-parse. Blocking: call it off the loop. RAISES when the file cannot be
    read or parsed (a half-written file): the copy then stays as it was."""
    _load()


def switch(env_value: Any, declared: bool) -> bool:
    """A section's ``enabled``, unless the environment says otherwise."""
    said = str(env_value or "").strip().lower()
    if said in ("0", "false", "no", "off"):
        return False
    if said in ("1", "true", "yes", "on"):
        return True
    return bool(declared)


async def prewarm() -> bool:
    """Parse the file now, on a worker thread, so the first reader on the
    loop finds it parsed; then :func:`follow` it. False when it cannot be
    read (each reader then says so in its own terms). NEVER raises."""
    try:
        await asyncio.to_thread(_whole)
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PolicyFile] the policy file could not be read ahead of its readers: %s", exc)
        return False
    _start_follow()
    return True


_FOLLOW: Dict[str, Any] = {}


def _start_follow() -> None:
    task = _FOLLOW.get("task")
    if task is not None and not task.done():
        return
    try:
        _FOLLOW["task"] = asyncio.get_running_loop().create_task(follow(), name="policy-file-follow")
    except RuntimeError:
        pass                                            # no loop: readers parse on change, as before


async def follow() -> None:
    """Re-parse the file off the loop each time the kernel says it changed
    (``file_watch``: kqueue; a file renamed over it included). While it runs
    and its last parse held, readers take its copy without looking at the
    disk; a failed parse, or its end, hands the looking back to them.
    Without kqueue, readers parse on change as before. Ends when cancelled.
    NEVER raises."""
    from backend.core import file_watch

    if not file_watch.available():
        return
    loop = asyncio.get_running_loop()
    path: Optional[Any] = None
    try:
        path = location()
        if path is None:
            return
        watch = await loop.run_in_executor(None, file_watch.FileWatch, (path,))
    except Exception:  # noqa: BLE001
        logger.debug("[PolicyFile] the policy file is not followed", exc_info=True)
        return
    woken = asyncio.Event()
    loop.add_reader(watch.fileno(), woken.set)
    token = object()                                    # this follow's own mark (a cancelled one never clears a newer one's)
    try:
        while True:
            # Parsed AFTER the watch is armed: a change made before it is in
            # this parse, one made after it wakes the watch.
            try:
                await loop.run_in_executor(None, _load)
                _mark_followed(token, True)
            except Exception as exc:  # noqa: BLE001 -- a half-written file: readers look themselves until it parses
                _mark_followed(token, False)
                logger.debug("[PolicyFile] re-parse after a change failed: %s", exc)
            await woken.wait()
            woken.clear()                               # before the events are taken: a later one wakes again
            await loop.run_in_executor(None, watch.drain)
    finally:
        _mark_followed(token, False)
        loop.remove_reader(watch.fileno())
        watch.close()


_LISTENERS: Dict[object, Callable[[], None]] = {}


def on_change(tell: Callable[[], None]) -> Callable[[], None]:
    """Call *tell* (on the follow's loop) after each change of the file that
    parsed; returns how to stop. Nothing is told where the file is not followed."""
    mark = object()
    _LISTENERS[mark] = tell

    def stop() -> None:
        _LISTENERS.pop(mark, None)
    return stop


def tell_changed() -> None:
    for tell in list(_LISTENERS.values()):
        try:
            tell()
        except Exception:  # noqa: BLE001 -- one listener's fault is its own
            logger.debug("[PolicyFile] a listener failed", exc_info=True)


def _mark_followed(token: object, followed: bool) -> None:
    """Readers take the parsed copy as it stands (*followed*), or look at the
    disk themselves; a follow clears only its own mark."""
    with _GUARD:
        if followed:
            _READ["followed"] = token
        elif _READ.get("followed") is token:
            del _READ["followed"]
    if followed:
        tell_changed()


def reset_for_tests() -> None:
    _LISTENERS.clear()
    with _GUARD:
        _READ.clear()
    task = _FOLLOW.pop("task", None)
    if task is not None and not task.done():
        try:
            task.cancel()
        except RuntimeError:
            pass                                        # its loop is already closed


__all__ = ["DuplicatePolicyKeyError", "on_change", "parse_strict", "refresh", "section", "sections", "switch", "tell_changed"]
