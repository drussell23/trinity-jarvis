"""ax_readers -- each app's changed places are read beside the others', never one after another.

An app has its own thread and its own short queue, so one that hangs holds up
its own places only. A place asked for again while it waits is read once, with
the newest question. A full queue gives up its oldest place, and that is said:
nothing asked for ends without an answer.

An app that does not answer in time is *slow*. What waits for it is answered so
too, it is not asked again, and ``slow`` is told once (``ax_watch`` then takes
its observer away). ``told`` and ``slow`` are called on the app's own thread.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional, Tuple

from backend.ghost_hands.ax_resolve import Answer, Found

logger = logging.getLogger(__name__)

#: What reads one place (or one element that spoke) of one app; made on the app's own thread, on first use.
Resolve = Callable[[Any], Found]
#: ``(pid, question, found)``; found None: given up unread, there were too many.
Told = Callable[[int, Any, Optional[Found]], None]


class AppReader:
    def __init__(self, pid: int, make: Callable[[int], Resolve], most: int, told: Told, slow: Callable[[int], None]) -> None:
        if most < 1:
            raise ValueError("queue_places is at least 1")
        self._pid, self._make, self._most, self._told, self._slow = pid, make, most, told, slow
        self._waiting: "OrderedDict[Any, Any]" = OrderedDict()
        self._changed, self._closed = threading.Condition(), False
        self._thread = threading.Thread(target=self._run, name=f"ax-reader-{pid}", daemon=True)
        self._thread.start()

    def ask(self, place: Any, question: Any) -> bool:
        """Read *place* and answer *question* with it; False: this reader has ended."""
        dropped = None
        with self._changed:
            if self._closed:
                return False
            self._waiting.pop(place, None)
            self._waiting[place] = question
            if len(self._waiting) > self._most:
                dropped = self._waiting.popitem(last=False)
            self._changed.notify()
        if dropped is not None:
            self._told(self._pid, dropped[1], None)
        return True

    def close(self) -> None:
        """The app quit or is not listened to any more. Never waits for the app."""
        with self._changed:
            self._closed = True
            self._waiting.clear()
            self._changed.notify()

    def _next(self) -> Optional[Tuple[Any, Any]]:
        with self._changed:
            self._changed.wait_for(lambda: self._waiting or self._closed)
            return None if self._closed else self._waiting.popitem(last=False)

    def _run(self) -> None:
        resolve: Optional[Resolve] = None
        while (taken := self._next()) is not None:
            place, question = taken
            try:
                resolve = resolve or self._make(self._pid)
                found = resolve(place)
            except Exception:  # noqa: BLE001 -- nothing is known of it: read another way, as a slow one is
                logger.warning("[AXReader] app %s could not be read", self._pid, exc_info=True)
                found = Found(Answer.SLOW)
            if found.answer is Answer.SLOW:
                return self._give_up(question)
            if not self._closed:                                  # closed meanwhile: nobody waits for it
                self._told(self._pid, question, found)

    def _give_up(self, question: Any) -> None:
        with self._changed:
            left = [] if self._closed else [question, *self._waiting.values()]
            told, self._closed = not self._closed, True
            self._waiting.clear()
        for one in left:
            self._told(self._pid, one, Found(Answer.SLOW))
        if told:
            self._slow(self._pid)


class Readers:
    """The readers of the apps that are listened to (``ObserverPool``'s answer, as it changes)."""

    def __init__(self, make: Callable[[int], Resolve], most: int, told: Told, slow: Callable[[int], None]) -> None:
        self._start = lambda pid: AppReader(pid, make, most, told, slow)
        self._held: Dict[int, AppReader] = {}

    def attach(self, pid: int) -> None:
        if pid not in self._held:
            self._held[pid] = self._start(pid)

    def detach(self, pid: int) -> None:
        reader = self._held.pop(pid, None)
        if reader is not None:
            reader.close()

    def ask(self, pid: int, place: Any, question: Any) -> bool:
        """False: nobody listens to this app, or it is slow. Its place is read another way."""
        reader = self._held.get(pid)
        return reader is not None and reader.ask(place, question)


__all__ = ["AppReader", "Readers"]
