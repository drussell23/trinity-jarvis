"""
ring_commits - a ring's commits, told to every reader in this process that waits on them.

A ring's wake channel has ONE taker: the stream's own reader
(``FramePipeline``) drains it before reading the ring, so a second reader
waiting on the same descriptor would lose every wake the first one took.
Another in-process reader that needs to know WHEN the picture changed -- a
window settling after an action (``window_settle``) -- waits here instead:
the taker tells this module once per wake (:func:`woke`), and once when the
stream ends (:func:`ended`), and every waiter is woken from it. Nothing is
polled: a waiter sleeps until a wake or the end, or the moment it chose to
decide by.

What changed is not carried here: a waiter reads that from the ring itself
(``ShmFrameReader.changes_since``), so two waiters never see different
accounts of one commit.

The same wake, for anything else told in steps (:class:`Signal`): an owner
tells each step, and every waiter sleeps until the next one -- ghost_sight
tells when the streams of JARVIS's display start and stop
(``ghost_sight.streams_changed``).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict, Optional, Set


@dataclass
class _Tap:
    generation: int = 0                     # wakes told so far
    ended: str = ""                         # why the stream ended ("" while it runs)
    waiters: Set["asyncio.Future[None]"] = field(default_factory=set)

    def wake_all(self) -> None:
        for waiter in list(self.waiters):
            if not waiter.done():
                waiter.set_result(None)
        self.waiters.clear()


_TAPS: Dict[bytes, _Tap] = {}


def opened(ring: bytes) -> None:
    """*ring*'s stream runs in this process, and its taker will tell its wakes."""
    _TAPS[ring] = _Tap()


def woke(ring: bytes) -> None:
    """The taker of *ring*'s wake channel took a wake (frames were committed)."""
    tap = _TAPS.get(ring)
    if tap is not None:
        tap.generation += 1
        tap.wake_all()


def ended(ring: bytes, why: str) -> None:
    """*ring*'s stream ended (*why*); waiters are told, and the tap is gone."""
    tap = _TAPS.pop(ring, None)
    if tap is not None:
        tap.ended = why or "the stream ended"
        tap.wake_all()


@dataclass(frozen=True)
class Watch:
    """A reader's place in one ring's wakes."""

    ring: bytes
    _tap: _Tap

    @property
    def generation(self) -> int:
        return self._tap.generation

    @property
    def ended(self) -> str:
        """Why the stream ended, or "" while it runs."""
        return self._tap.ended

    def waiter(self, seen: int) -> "asyncio.Future[None]":
        """A future done at the first wake after generation *seen* (at once
        when there has been one, or the stream has ended)."""
        future: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()
        if self._tap.generation != seen or self._tap.ended:
            future.set_result(None)
        else:
            self._tap.waiters.add(future)
            future.add_done_callback(self._tap.waiters.discard)
        return future


class Signal:
    """Steps told by one owner, waited on by any reader in this process:
    :meth:`tell` is one step; :meth:`watch` is a reader's place, whose
    :meth:`Watch.waiter` is done at the next step (at once when one was told
    since). A signal never ends."""

    def __init__(self) -> None:
        self._tap = _Tap()

    def tell(self) -> None:
        self._tap.generation += 1
        self._tap.wake_all()

    def watch(self) -> Watch:
        return Watch(b"", self._tap)

    def close(self) -> None:
        """Every waiter woken (tests; shutdown): nothing more is told."""
        self._tap.wake_all()


def watch(ring: bytes) -> Optional[Watch]:
    """*ring*'s wakes, or None when no stream in this process writes it."""
    tap = _TAPS.get(ring)
    return Watch(ring, tap) if tap is not None else None


def reset_for_tests() -> None:
    for tap in _TAPS.values():
        tap.wake_all()
    _TAPS.clear()


__all__ = ["Signal", "Watch", "ended", "opened", "reset_for_tests", "watch", "woke"]
