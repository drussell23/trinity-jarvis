"""site_permission -- the user's permission to read one web site, for one task.

A browser's pages stay on this Mac (``sending_rule``). While a command holds a permission, the pages
of ONE site may be read for it (operator locks, 2026-12-29):

* **Only the user gives it.** :func:`from_words` takes a site and nothing else: the words it is
  checked against are the command's own (``command_identity.command_words``), never a caller's. The
  site must stand in them, and the judge that sees only those words must say they ask for it
  (``intent_audit.site_directive``) -- "don't open example.com" names it too. The command itself must
  be known to be the user's: spoken in the owner's voice, or typed in a client that says so. Anything
  less is :class:`AskFirst`: then only their yes to JARVIS's own question gives it
  (:func:`from_consent`), and for a command not known to be theirs nothing does.
* **It ends** with its command, when it is revoked, when nothing was read for ``idle_timeout_s``, at
  ``max_lifetime_s`` whatever was read, and after ``max_reads_per_task``. The clock goes on while the
  Mac sleeps.
* **It lives in memory only:** it cannot be copied, pickled or printed, and no log names its site.

It is a permission to READ. It says nothing of sending, buying, deleting or posting, which still ask;
and a page that is private stays home with it as without (:func:`verdict`).
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator, List, NoReturn, Optional, Set, Tuple

from backend.core import site_origin
from backend.core.egress_verdict import CLEAN, Verdict, sensitive, unknown

logger = logging.getLogger(__name__)

#: Only this module makes a permission.
_MINT = object()
#: Marks that end a word but are no part of a host in it.
_AROUND = ".,;:!?()[]{}<>\"'“”‘’…"


class AskFirst(Exception):
    """The user's words do not give this permission by themselves (:attr:`reason`): ask them."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _now() -> float:
    """Seconds that also pass while the machine sleeps (``time.monotonic`` stops on macOS)."""
    clock = getattr(time, "CLOCK_BOOTTIME", getattr(time, "CLOCK_MONOTONIC", None))
    return time.monotonic() if clock is None else time.clock_gettime(clock)


class SitePermission:
    """One live permission. Made only by :func:`from_words` and :func:`from_consent`."""

    __slots__ = ("_origin", "_limits", "_idle_s", "_ends", "_last", "_left", "_over", "_clock", "_lock", "_window",
                 "__weakref__")

    def __init__(self, origin: site_origin.Origin, limits: site_origin.Limits, clock: Callable[[], float],
                 *, mint: object) -> None:
        if mint is not _MINT:
            raise TypeError("a site permission is given by the user only")
        said = site_origin.declared()
        self._origin, self._limits, self._clock, self._lock = origin, limits, clock, threading.Lock()
        self._idle_s, self._left = float(said["idle_timeout_s"]), int(said["max_reads_per_task"])
        self._last = clock()
        self._ends = self._last + float(said["max_lifetime_s"])
        self._over, self._window = "", None

    def __reduce_ex__(self, _protocol: Any) -> NoReturn:
        raise TypeError("a site permission is not copied or written down")

    def __repr__(self) -> str:
        return "SitePermission(ended)" if self._over else "SitePermission(live)"

    def _ended(self, now: float) -> str:
        if not self._over:
            self._over = ("lifetime" if now >= self._ends else "idle" if now - self._last >= self._idle_s
                          else "reads" if self._left <= 0 else "")
        return self._over

    def revoke(self, reason: str) -> None:
        """It is over, for good."""
        with self._lock:
            self._over = self._over or reason

    def read(self, address: Optional[str]) -> Verdict:
        """Whether the page at *address* may be read under it, now. A yes counts as one read."""
        with self._lock:
            now = self._clock()
            if self._ended(now):
                return unknown(f"site_permission_over_{self._over}")
            said = self._page(address)
            if said == CLEAN:
                self._last, self._left = now, self._left - 1
            return said

    def bound(self, pid: int, window_id: int) -> Verdict:
        """Whether this is the window it is used for: the first one it read, and no other."""
        with self._lock:
            self._window = self._window or (pid, window_id)
            return CLEAN if self._window == (pid, window_id) else unknown("another_window")

    def used_in(self, pid: Any) -> bool:
        return self._window is not None and self._window[0] == pid

    def covers(self, address: Optional[str]) -> Verdict:
        """Whether *address* is a page of its site that is not private. Counts nothing, and says
        nothing of whether the permission is over."""
        return self._page(address)

    def _page(self, address: Optional[str]) -> Verdict:
        try:
            if site_origin.of(address, self._limits) != self._origin:
                return unknown("another_site")
            return sensitive("private_page") if site_origin.private_page(str(address), self._limits) else CLEAN
        except site_origin.NotASite as exc:
            return unknown(f"address_{exc.reason}")


_HELD: ContextVar[Optional[SitePermission]] = ContextVar("jarvis_site_permission", default=None)
_LIVE: Set[SitePermission] = set()
_LIVE_LOCK = threading.Lock()
#: The desktop watch that tells this module, once it does.
_FOLLOWED: List[Any] = []


@contextmanager
def holding(permission: SitePermission) -> Iterator[SitePermission]:
    """Run the enclosed task with *permission*; it is over when the task is, however it ends."""
    token = _HELD.set(permission)
    with _LIVE_LOCK:
        _LIVE.add(permission)
    _follow_desktop()
    try:
        yield permission
    finally:
        permission.revoke("task_ended")
        with _LIVE_LOCK:
            _LIVE.discard(permission)
        _HELD.reset(token)


def revoke_all(reason: str, *, pid: Optional[int] = None) -> int:
    """End every permission in force ("stop looking", a locked screen), or those used in the app *pid*
    (it quit). How many."""
    with _LIVE_LOCK:
        live: Tuple[SitePermission, ...] = tuple(p for p in _LIVE if pid is None or p.used_in(pid))
    for permission in live:
        permission.revoke(reason)
    if live:
        logger.info("[SitePermission] %d ended: %s", len(live), reason)
    return len(live)


def _on_desktop(event: Any) -> None:
    from backend.core import desktop_watch
    if event.kind == desktop_watch.SCREENS_SLEPT:
        revoke_all("screens_slept")
    elif event.kind == desktop_watch.APP_TERMINATED and event.detail.get("pid") is not None:
        revoke_all("browser_quit", pid=event.detail["pid"])


def _follow_desktop() -> None:
    """Hear of the screens sleeping and apps quitting, once per watch. Where nothing says it, the
    window that is gone and the screen that is locked refuse the next read (``page_words``)."""
    from backend.core import desktop_watch
    watch = desktop_watch.get_desktop_watch()
    with _LIVE_LOCK:
        if _FOLLOWED and _FOLLOWED[0] is watch:
            return
        _FOLLOWED[:] = [watch]
    watch.subscribe(_on_desktop)


def verdict(address: Optional[str]) -> Verdict:
    """Whether the page at *address* may be read for the task in this context. Without a permission,
    and once its command is stopped, it may not."""
    from backend.core import command_cancel
    held = _HELD.get()
    if held is None:
        return unknown("no_site_permission")
    if command_cancel.interrupted():
        held.revoke("command_stopped")
    return held.read(address)


def held() -> bool:
    """Whether the task in this context has a permission at all (it may be over: see :func:`verdict`)."""
    return _HELD.get() is not None


def bound(pid: int, window_id: int) -> Verdict:
    """:meth:`SitePermission.bound` for the task in this context."""
    permission = _HELD.get()
    return unknown("no_site_permission") if permission is None else permission.bound(pid, window_id)


def covers(address: Optional[str]) -> Verdict:
    """:func:`verdict` for a frame of a page being read: not a read of its own, so none is counted."""
    permission = _HELD.get()
    return unknown("no_site_permission") if permission is None else permission.covers(address)


def _stands_in(site: site_origin.Origin, words: str, known: site_origin.Limits) -> bool:
    for word in words.split():
        try:
            bare = word.strip(_AROUND)
            said = site_origin.of(bare, known) if "://" in bare else site_origin.named(bare, known)
        except site_origin.NotASite:
            continue
        if said == site:
            return True
    return False


async def _is_the_users() -> bool:
    """Whether the command in this context is known to come from the user. One that does not say how
    it came (a background job, an old client) is not."""
    from backend.core import voice_gate
    from backend.core.command_identity import command_utterance
    utterance = command_utterance.get()
    if utterance is None:
        return False
    if not utterance.spoken:
        return True
    if utterance.addressed is False:
        return False
    check = voice_gate.current_speaker_check()
    if check is None or check.utterance is not utterance:
        check = voice_gate.SpeakerCheck.begin(utterance)
    return (await check.result()).standing is voice_gate.Standing.VERIFIED_OWNER


async def from_words(host: str, *, brain: Any = None, clock: Callable[[], float] = _now) -> SitePermission:
    """The permission the user's own words for this command give to read *host*. Raises
    :class:`AskFirst` when they do not, and ``NotASite`` when *host* is none."""
    from backend.core import intent_audit
    from backend.core.command_identity import command_words
    known = site_origin.limits()
    site, words = site_origin.named(host, known), command_words.get() or ""
    if site_origin.declared()["require_explicit_confirm"] is not False:
        raise AskFirst("always_asked")
    if not _stands_in(site, words, known):
        raise AskFirst("not_named")
    if not await _is_the_users():
        raise AskFirst("not_known_to_be_the_user")
    if not (await intent_audit.site_directive(host, words, brain=brain)).directs:
        raise AskFirst("not_asked_for")
    return SitePermission(site, known, clock, mint=_MINT)


async def from_consent(host: str, *, clock: Callable[[], float] = _now) -> SitePermission:
    """The permission the user gives by answering yes, through the one approval flow, to a question
    that names the site and nothing a page or a model wrote. Raises like :func:`from_words`."""
    from backend.core.agentic_safety_gate import PlanAudit, StepAssessment
    from backend.core.headless_command import action_gate
    known = site_origin.limits()
    site = site_origin.named(host, known)
    if not await _is_the_users():
        raise AskFirst("not_known_to_be_the_user")
    asked = f"read the page of {site.host} that your browser shows, for this one task"
    audit = PlanAudit(steps=[StepAssessment(0, asked, "action", "yellow", "its words go to the model", True)])
    if await action_gate().confirm(audit, asked) is not True:
        raise AskFirst("not_approved")
    return SitePermission(site, known, clock, mint=_MINT)


__all__ = ["AskFirst", "SitePermission", "bound", "covers", "from_consent", "from_words", "held", "holding", "revoke_all", "verdict"]
