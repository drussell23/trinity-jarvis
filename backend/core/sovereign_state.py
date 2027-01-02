"""sovereign_state -- the kernel's side of the one memory verdict: where it is, and how to read it.

The contract (the schema, the tier gate, the fail-closed judgement, the
atomic publish) is ``sovereign_observer.verdict``: the observer writes it and
imports nothing outside the standard library, so the contract lives there and
is imported here, once. This module adds what only the kernel can do: read
the policy (YAML), name the file's place (``state_dirs``), ask the OS backend
for this boot's id, and follow the file without polling (lock 5).

A reader never reads the machine's memory itself: it acts on :func:`watch`'s
readings, and on the stale posture whenever there is no trustworthy verdict.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Sequence, Tuple, TypeVar

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

from backend.core.sovereign_observer.verdict import (  # noqa: F401 -- the contract, re-exported
    SCHEMA, SCHEMA_VERSION, ContractError, Publisher, Reading, Settings, SovereignState, Tier, TierGate,
    clock, decode, encode, held, judge, now_ns, parse, publish, text_at)

SECTION = "memory_sovereign"


def settings() -> Settings:
    """The policy's ``memory_sovereign.state``, its lease derived from the
    observer's longest interval. Raises ValueError naming what is wrong."""
    from backend.core import policy_file
    section = policy_file.section(SECTION) or {}
    observer = section.get("observer") or {}
    calm = observer.get("calm_interval_s")
    if isinstance(calm, bool) or not isinstance(calm, (int, float)) or calm <= 0:
        raise ValueError("memory_sovereign.observer.calm_interval_s is not a positive number in the policy")
    return parse(section.get("state"), float(calm))


def path(s: Settings) -> Path:
    """Where this machine keeps the verdict (``state_dirs``: runtime/memory)."""
    return state_dirs.get().ensure("runtime", "memory") / s.file_name


def boot_session() -> str:
    """This boot's id from the OS backend; "" where there is none (every
    verdict is then stale: fail closed)."""
    from backend.core.sovereign_observer import platform_backend
    backend, _ = platform_backend.load()
    reader = getattr(backend, "boot_session", None)
    try:
        return reader() if reader is not None else ""
    except OSError:
        return ""


def rung(s: Settings, tier: str) -> int:
    """How high *tier* stands: 0 for the calm tier, n for ``tiers[n - 1]``.
    Raises ValueError for a name the policy does not have."""
    if tier == s.calm_tier:
        return 0
    for level, found in enumerate(s.tiers, start=1):
        if found.name == tier:
            return level
    raise ValueError(f"{tier!r} is not a tier in memory_sovereign.state")


def deficit_mb(s: Settings, state: SovereignState) -> float:
    """How much memory must be freed for *state*'s tier to be left: up to
    that tier's exit band (0 at the calm tier)."""
    level = rung(s, state.pressure_tier)
    if level == 0:
        return 0.0
    return max(0.0, s.tiers[level - 1].exit_above_mb - state.available_headroom_mb)


def act_at(s: Settings, judge_name: str, key: str) -> int:
    """The rung a judge acts at: ``memory_sovereign.judges.<judge_name>.<key>``,
    a tier name. Raises ValueError when it is missing or not a tier."""
    from backend.core import policy_file
    judges = (policy_file.section(SECTION) or {}).get("judges") or {}
    tier = (judges.get(judge_name) or {}).get(key)
    if not isinstance(tier, str):
        raise ValueError(f"memory_sovereign.judges.{judge_name}.{key} is not a tier name in the policy")
    return rung(s, tier)


def read(where: Path, *, boot: str, s: Settings) -> Reading:
    """The verdict at *where*, judged now. Never raises."""
    try:
        text: Optional[str] = text_at(where, s.busy_wait_s)
    except (OSError, UnicodeDecodeError):
        text = None
    return judge(text, now=now_ns(), boot=boot, clock_name=clock(), stale_posture=s.stale_posture)


#: What :func:`_fresh` learns once per folder layout (``state_dirs``):
#: the policy's settings, where the verdict is kept, and this boot's id.
_here: Dict[str, Any] = {}


def _fresh() -> Tuple[Optional[SovereignState], str]:
    """(this machine's verdict if it is fresh, else None; why not, in words). One small read. Never raises."""
    try:
        layout = state_dirs.get()
        if _here.get("layout") is not layout:                    # learned whole, once per folder layout
            s = settings()
            _here.update(layout=layout, s=s, path=path(s), boot=boot_session())
        reading = read(_here["path"], boot=_here["boot"], s=_here["s"])
    except (OSError, ValueError, state_dirs.StateDirError) as exc:
        return None, f"no memory verdict: {exc}"
    return reading.state, f"no fresh memory verdict: {reading.why}"


def held_work() -> str:
    """Why no new work may start now (``HOLD_NEW_WORK``), by this machine's fresh verdict; "" when it may.
    No verdict holds nothing: a hold needs evidence. Never raises."""
    return held(_fresh()[0])


def fresh_tier() -> Tuple[Optional[str], str]:
    """(the tier of this machine's verdict if it is fresh, else None; what
    decided, in words), for a judge that asks when it needs an answer (one
    small read; :func:`watch` is the way to be told of changes). None when
    there is no verdict, its lease ran out, or another boot wrote it. Never
    raises."""
    state, why = _fresh()
    if state is None:
        return None, why
    return state.pressure_tier, f"memory verdict {state.pressure_tier}"


Step = TypeVar("Step")


def judged_as(judge_name: str, tier: str, ladder: Sequence[Tuple[Step, str]], calm: Step) -> Step:
    """Where *tier* puts a judge on its own scale: the first of *ladder*
    (strictest first: (step, policy key)) whose tier (``act_at``) *tier*
    has reached, else *calm*. Raises ValueError for a tier or key the
    policy does not have."""
    s = _here.get("s") or settings()
    at = rung(s, tier)
    for step, key in ladder:
        if at >= act_at(s, judge_name, key):
            return step
    return calm


class Follower:
    """A reader's cache: re-reads only when the file's identity (a rename
    over it) or size changed since the last read, else answers from the
    last reading re-judged for its lease. Woken by ``file_watch``; this is
    what it does on each wake."""

    def __init__(self, path: Path, *, boot: str, s: Settings) -> None:
        self._path, self._boot, self._s = path, boot, s
        self._seen: Optional[Tuple[int, int, int]] = None
        self._text: Optional[str] = None
        self._held: Optional[SovereignState] = None
        self._newest_ns = 0                     # publish time of the newest verdict ever taken

    def poll(self) -> Reading:
        try:
            st = os.stat(self._path)
            ident: Optional[Tuple[int, int, int]] = (st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError:
            ident = None
        if ident != self._seen:
            self._seen = ident
            try:
                self._text = text_at(self._path, self._s.busy_wait_s) if ident else None
            except (OSError, UnicodeDecodeError):
                self._text = self._seen = None  # not read, so not seen: the next wake reads it again
        reading = judge(self._text, now=now_ns(), boot=self._boot, clock_name=clock(),
                        stale_posture=self._s.stale_posture, after_ns=self._newest_ns - 1)
        self._held = reading.state
        if reading.state is not None:
            self._newest_ns = reading.state.published_mono_ns
        return reading

    def seconds_left(self) -> Optional[float]:
        """Until the verdict last taken expires; None when none is held."""
        held = self._held
        if held is None:
            return None
        return max(0.0, (held.published_mono_ns + held.lease_ttl_ns - now_ns()) / 1e9)


async def _pump(path: Path, armed: asyncio.Event, woken: asyncio.Event) -> None:
    """Set *armed* once the kernel watches *path* and its folder, then
    *woken* on each word that either changed. Returns after arming where
    the system cannot say (no kqueue)."""
    from backend.core import file_watch
    try:
        async for _ in file_watch.follow([path]):
            (woken if armed.is_set() else armed).set()
    finally:
        armed.set()                       # a watch that failed must not hold the reader


def _key(reading: Reading) -> Tuple[str, int]:
    return reading.posture, -1 if reading.state is None else reading.state.generation_seq


async def watch(path: Path, *, boot: str, s: Settings) -> AsyncIterator[Reading]:
    """Each reading that differs from the last (posture or generation),
    without polling: one at once, then on a change of the file and when the
    verdict held runs out its lease (a lease ends without any file event; a
    reader woken only by the kernel would keep a dead verdict). Armed before
    the first read, so no change is missed between them. Where the kernel
    cannot say (no kqueue) the policy's lease is the longest wait."""
    from backend.core.async_offload import call_off_loop
    follower, armed, woken = Follower(path, boot=boot, s=s), asyncio.Event(), asyncio.Event()
    pump = asyncio.ensure_future(_pump(path, armed, woken))
    try:
        await armed.wait()
        last: Optional[Tuple[str, int]] = None
        while True:
            woken.clear()
            reading = await call_off_loop(follower.poll)
            if _key(reading) != last:
                last = _key(reading)
                yield reading
            await _sleep(woken, follower.seconds_left(), s.lease_ttl_s if pump.done() else None)
    finally:
        pump.cancel()


async def _sleep(woken: asyncio.Event, lease_left: Optional[float], ceiling: Optional[float]) -> None:
    """Until *woken* or the first of the lease's end and *ceiling*."""
    from backend.core.async_offload import set_within
    waits = [w for w in (lease_left, ceiling) if w is not None]
    await set_within(woken, min(waits) if waits else None)


__all__ = ["ContractError", "Follower", "Publisher", "Reading", "SCHEMA", "SCHEMA_VERSION", "Settings",
           "SovereignState", "Tier", "TierGate", "act_at", "boot_session", "clock", "decode", "deficit_mb", "encode",
           "fresh_tier", "held", "held_work", "judge", "judged_as", "now_ns", "parse", "path", "publish", "read", "rung", "settings", "text_at",
           "watch"]
