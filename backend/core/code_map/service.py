"""The code map's own program: small questions answered from the file on disk.

``python -m backend.core.code_map.service --dir D --db FILE --root REPOSITORY [--ready-fd N]``

It never holds the map. Reading the repository is a second program's work
(``refresh``), which ends when it is done or at its memory limit, and is started
again for what is left: its memory goes back each time. This one only asks the
store, one question at a time on a thread of its own.

An ``ask`` names a ``question`` and its arguments; the answer has ``rows``, ``cut``
(there was more than fits the policy's caps) and ``behind`` (files changed and are
still being read). Until the repository was read whole once, a question is refused.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.core import helper_program as hp, owned_process
from backend.core.code_map import refresh, store
from backend.core.code_map.policy import Policy, current

logger = logging.getLogger("JARVIS.CodeMap")
ROOT = Path(__file__).resolve().parents[3]


def _word(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise hp.Unfit("a name must be a text")
    return value


def _words(value: Any) -> List[str]:
    if not isinstance(value, list) or not value or not all(isinstance(v, str) and v for v in value):
        raise hp.Unfit("a list of texts is needed")
    return value


#: question: (its argument, how that is checked)
QUESTIONS: Dict[str, Tuple[str, Callable[[Any], Any]]] = {
    "find_symbols": ("names", _words), "callers_of": ("name", _word), "callees_of": ("name", _word),
    "search": ("words", _word), "impact_radius": ("paths", _words)}


def fitting(rows: Sequence[Dict[str, Any]], most_bytes: int) -> List[Dict[str, Any]]:
    """The first of *rows* that fit in *most_bytes* of JSON."""
    used = 0
    for at, row in enumerate(rows):
        used += len(json.dumps(row)) + 2        # as daemon_link.encode writes it, with what stands between
        if used > most_bytes:
            return list(rows[:at])
    return list(rows)


class Reading:
    """Keeps the stored map up to date: one run of *command* at a time, again for what is left or came since."""

    def __init__(self, command: Sequence[str], stay: hp.Stay, grace_s: float) -> None:
        self._command, self._stay, self._grace_s = list(command), stay, grace_s
        self._again = False
        self._task: Optional["asyncio.Task[None]"] = None
        self._proc: Any = None
        self.trouble = ""

    @property
    def busy(self) -> bool:
        return self._task is not None

    def wanted(self) -> None:
        self._again = True
        if self._task is None:
            self._stay.begin()
            self._task = asyncio.get_running_loop().create_task(self._runs())
            self._task.add_done_callback(self._ended)

    def _ended(self, task: "asyncio.Task[None]") -> None:
        self._task = None
        self._stay.done()
        if not task.cancelled() and task.exception() is not None:
            self.trouble = f"the files could not be read ({type(task.exception()).__name__})"
            logger.warning("[CodeMap] %s: %r", self.trouble, task.exception())
        elif self._again and not task.cancelled():
            self.wanted()               # asked for after the last look at it

    async def _runs(self) -> None:
        while self._again:
            self._again = False
            code = await self._one()
            while code == refresh.LEFT:
                code = await self._one()
            self.trouble = "" if code == 0 else f"the files could not be read (exit {code})"
            if code:
                logger.warning("[CodeMap] %s", self.trouble)

    async def _one(self) -> int:
        # On the loop (a few ms): a close that comes meanwhile always finds the process it has to end.
        self._proc = subprocess.Popen(self._command, cwd=str(ROOT), env=owned_process.bound_to(),
                                      stdin=subprocess.DEVNULL, start_new_session=True)
        return await asyncio.to_thread(self._proc.wait)

    async def close(self) -> None:
        if self._task is not None:
            task = self._task
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await owned_process.stop_process(self._proc, grace_s=self._grace_s)


class CodeMap:
    """What the program answers (``helper_program.Service``)."""

    def __init__(self, db: Path, policy: Policy, reading: Reading) -> None:
        self._db, self._policy, self._reading = db, policy, reading
        self._asker: Optional[store.Asker] = None
        self._thread = ThreadPoolExecutor(1, thread_name_prefix="code-map")
        self.hello: Dict[str, Any] = {"map": store.SHAPE}
        reading.wanted()

    async def answer(self, wanted: Dict[str, Any]) -> Dict[str, Any]:
        question = wanted.get("question")
        if question == "refresh":
            self._reading.wanted()
            return {"rows": [], "cut": False, "behind": True}
        if question not in QUESTIONS:
            raise hp.Unfit("no such question")
        argument, checked = QUESTIONS[question]
        asked = [checked(wanted.get(argument))]
        if question == "impact_radius":
            asked.append(self._capped(wanted.get("max_hops"), "max_hops"))
        most = self._capped(wanted.get("limit"), "max_nodes_per_query")
        found = await asyncio.get_running_loop().run_in_executor(self._thread, self._looked_up, question, asked, most)
        rows = fitting(found.rows, self._policy.counts["max_response_bytes"])
        return {"rows": rows, "cut": found.cut or len(rows) < len(found.rows), "behind": self._reading.busy}

    def _capped(self, value: Any, cap: str) -> int:
        """What was asked for, up to the policy's *cap*; the cap itself when nothing was."""
        most = self._policy.counts[cap]
        if value is None:
            return most
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise hp.Unfit("a limit must be a whole number above zero")
        return min(value, most)

    def _looked_up(self, question: str, asked: List[Any], most: int) -> store.Answer:
        """On the one thread the connection to the store belongs to."""
        try:
            if self._asker is None:
                self._asker = store.Asker(self._db, self._policy.limits)
            whole = self._asker.whole()
        except sqlite3.OperationalError:
            whole = False           # not written yet
        if not whole:
            raise hp.Unfit(self._reading.trouble or "the repository is still being read for the first time")
        return getattr(self._asker, question)(*asked, most)

    def _let_go(self) -> None:
        if self._asker is not None:
            self._asker.close()

    async def close(self) -> None:
        await self._reading.close()
        await asyncio.get_running_loop().run_in_executor(self._thread, self._let_go)
        self._thread.shutdown()


def reader_command(db: Path, root: Path) -> List[str]:
    return [sys.executable, "-m", "backend.core.code_map.refresh", "--db", str(db), "--root", str(root)]


def _asked(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="code_map")
    for name in ("--dir", "--db", "--root"):
        parser.add_argument(name, type=Path, required=True)
    parser.add_argument("--ready-fd", type=int)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asked, policy = _asked(argv), current()
    if policy is None:
        return hp.SWITCHED_OFF
    if hp.hold(asked.dir) is None:
        return hp.TAKEN
    from brainstem import parent_watch

    parent_watch.install()

    def make(stay: hp.Stay) -> CodeMap:
        reading = Reading(reader_command(asked.db, asked.root), stay, policy.numbers["stop_grace_s"])
        return CodeMap(asked.db, policy, reading)
    logger.info("[CodeMap] serving %s (pid %s)", asked.root, os.getpid())
    logger.info("[CodeMap] over: %s", asyncio.run(hp.serve(asked.dir, policy.terms, make, asked.ready_fd)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
