"""capture_scope - which applications a capture stream may see, kept true while it runs.

A capture stream used to be handed the whole display: every window on it was
in every frame, and what must never be seen (a password manager, Messages, a
notification banner with a one-time code) was looked for AFTERWARDS, frame by
frame, by the gates downstream. Those gates stay. This is the layer before
them: what is off limits is never captured at all.

* The scope is an ALLOW list, and nothing is on it by default. A stream
  captures only the windows of the running applications the policy NAMES
  (``vision_loop.capture.scope.allowed_apps``, exact bundle ids) or that its
  owner was granted for that stream's lifetime. An application nobody named
  is in no frame, ever; one that cannot be named (no bundle id) is never in
  a scope. An empty list captures nothing; a list that cannot be read starts
  no stream.
* Denial wins. An application :mod:`backend.core.protected_apps` protects
  (its fixed denylist, the policy's sensitive classes -- the system's
  notification and password surfaces among them -- and the user's forbidden
  apps) is never in a scope, named or granted or not. One evaluator decides
  both: :func:`permitted`.
* ``whole_desktop`` is the other mode: every window is in the picture, so
  nothing on the Mac is black to JARVIS. What it shows may include protected
  pages, so it is LOCKED (:data:`SENDING_RULE_ENFORCED`) until the code that
  keeps those from being sent exists; no policy opens the lock.
* No scope, no stream: the native stream refuses to start without one
  (``StreamConfig.capture_scope``), whoever constructs it. A stream is made
  with its scope by :func:`scoped_stream`.
* One question per decision. Asking the capture source what is running takes
  most of a second (it lists every window). The stream is asked
  (``capturable_applications``), and builds its next filter from that same
  answer -- so deciding and applying a scope cost one listing, not two.
* :class:`ScopeKeeper` keeps a running stream's scope true. It is told when
  an application starts or quits (``desktop_watch``) and when the authorities
  change (the policy file, the user's preference files: ``file_watch``), and
  then: reads the policy as it is on disk now; if an application in the scope
  has become protected, shuts the stream's gate AT ONCE (no frame is kept
  from that moment); asks the capture source what is running; and changes the
  filter only when the scope really differs. While the filter is swapped the
  stream keeps no frame (``capture_filter_gate.h``); an application that is
  only being added costs nothing more than that swap. A change that fails
  with the gate shut leaves it shut -- it is tried again, paced and said by
  ``recurring_failure``.

Settings: the policy's ``vision_loop.capture.scope``. Nothing here is decided
by a list in code: who is named is the policy's answer, who is protected is
``protected_apps``' answer.
"""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Mapping, Optional, Tuple

from backend.core import protected_apps

logger = logging.getLogger(__name__)

#: A running application as the capture source names it: (bundle id, pid).
Application = Tuple[str, int]
Scope = FrozenSet[Application]

#: The keeper's name for ``recurring_failure`` (its pace and its saying).
SITE = "capture_scope.keeper"

#: The capture modes a policy may declare: only what is named, or everything.
ALLOWLIST = "allowlist"
WHOLE_DESKTOP = "whole_desktop"

#: The whole desktop, where an application's name stands (the native
#: CSightCapture/capture_scope.h has the same word). Never a bundle id.
ANYTHING = "*"
EVERYTHING: Scope = frozenset({(ANYTHING, 0)})
#: What :func:`may_be_seen` answers for the whole desktop. Known by being THIS
#: object: a list that merely holds the same word names nothing.
ANY_NAME: FrozenSet[str] = frozenset({ANYTHING})

#: Whether pictures and text of protected windows are kept from everything
#: that leaves this Mac (the operator's rule W2(a), 2026-12-29). They are not
#: yet: a look's picture goes to a cloud model as it was captured. Turned true
#: by the change that enforces the rule, never by a setting.
SENDING_RULE_ENFORCED = False


class ScopeUnsettled(RuntimeError):
    """The scope could not be worked out or applied; the stream keeps no
    frame it should not (it may keep none)."""


def setting(name: str) -> int:
    """The policy's ``vision_loop.capture.scope.<name>``, whole milliseconds.
    Raises RuntimeError when it is not declared: the stream does not start."""
    from backend.vision.realtime.frame_pipeline import capture_setting

    return max(1, round(capture_setting("scope", name)))


def _declared() -> Mapping[str, Any]:
    """The policy's ``vision_loop.capture.scope`` (empty when it is not a mapping)."""
    from backend.core import policy_file

    capture = policy_file.section("vision_loop").get("capture")
    scope = capture.get("scope") if isinstance(capture, Mapping) else None
    return scope if isinstance(scope, Mapping) else {}


def whole_desktop() -> bool:
    """Whether the policy asks for everything on the screen. Raises
    :class:`ScopeUnsettled` when it does and the lock is on, and when the
    policy cannot be read."""
    try:
        asked = _declared().get("mode") == WHOLE_DESKTOP
    except Exception as exc:  # noqa: BLE001 -- what is asked for cannot be read: nothing is captured
        raise ScopeUnsettled(f"the policy's capture scope cannot be read ({exc})") from None
    if asked and not SENDING_RULE_ENFORCED:
        raise ScopeUnsettled(f"vision_loop.capture.scope.mode is {WHOLE_DESKTOP!r}, and nothing yet keeps protected "
                             "pages from being sent: nothing is captured")
    return asked


def allow_list() -> FrozenSet[str]:
    """The policy's ``vision_loop.capture.scope.allowed_apps``: the bundle ids
    a stream may show, lowercased. Exact names, never patterns: what widens
    what is seen is spelled out. Raises :class:`ScopeUnsettled` when the
    policy cannot be read, when its mode is not ``allowlist`` or when the
    list is missing or malformed: nothing is captured then."""
    try:
        scope = _declared()
    except Exception as exc:  # noqa: BLE001 -- who is named cannot be read: nothing is captured
        raise ScopeUnsettled(f"the policy's capture scope cannot be read ({exc})") from None
    names = scope.get("allowed_apps")
    if scope.get("mode") != ALLOWLIST:
        raise ScopeUnsettled(f"vision_loop.capture.scope.mode is not {ALLOWLIST!r} in the policy "
                             f"({scope.get('mode')!r}): nothing is captured")
    if not isinstance(names, (list, tuple)) or not all(isinstance(name, str) and name.strip() for name in names):
        raise ScopeUnsettled("vision_loop.capture.scope.allowed_apps is not a list of bundle ids in the "
                             "policy: nothing is captured")
    return frozenset(name.strip().lower() for name in names)


def may_be_seen(granted: Iterable[str] = ()) -> FrozenSet[str]:
    """The bundle ids a stream may show now: the policy's allow list and what
    the stream's owner was *granted* for its lifetime (a grant ends with its
    stream). Still subject to :func:`permitted`. The whole desktop:
    :data:`ANY_NAME`. Raises :class:`ScopeUnsettled` as :func:`allow_list`
    and :func:`whole_desktop` do."""
    if whole_desktop():
        return ANY_NAME
    return allow_list() | frozenset(str(name).strip().lower() for name in granted)


def permitted(bundle: str, names: FrozenSet[str]) -> bool:
    """May an application be captured? THE evaluator, for every stream:
    never one that is protected -- whoever named or granted it -- and
    otherwise only one that is among *names*. The whole desktop shows
    everything; what of it may be SENT is another rule."""
    if names is ANY_NAME:
        return True
    norm = (bundle or "").strip().lower()
    if not norm or norm == ANYTHING or protected_apps.is_protected_app(norm):
        return False
    return norm in names


def allowed(running: Iterable[Application], names: FrozenSet[str]) -> Scope:
    """Of the *running* applications, those a stream may capture: the
    :func:`permitted` ones among *names*. Each bundle is judged once."""
    verdicts: Dict[str, bool] = {}
    scope = set()
    for bundle, pid in running:
        if bundle not in verdicts:
            verdicts[bundle] = permitted(bundle, names)
        if verdicts[bundle]:
            scope.add((bundle, int(pid)))
    return frozenset(scope)


def bundles(scope: Scope) -> List[str]:
    """The bundle ids of *scope*, each once, in name order (what the native
    stream is given)."""
    return sorted({application[0] for application in scope})


def decide(stream: Any, names: FrozenSet[str]) -> Scope:
    """The scope now: of what the capture source tells *stream* is running,
    the :func:`permitted` ones among *names*. Blocking (the source is asked;
    the stream builds its next filter from the same answer). Raises
    :class:`ScopeUnsettled` when the source does not say. The whole desktop
    needs no answer: what starts later is in it too."""
    if names is ANY_NAME:
        return EVERYTHING
    try:
        running = stream.capturable_applications()
    except RuntimeError as exc:
        raise ScopeUnsettled(str(exc)) from None
    return allowed(running, names)


def scoped_stream(extension: Any, window_id: int, config: Any,
                  granted: Iterable[str] = ()) -> Tuple[Any, Scope]:
    """A native capture stream for *window_id* (0: a display) made with its
    scope, not yet started, and that scope (for its :class:`ScopeKeeper`,
    which is given the same *granted*). Blocking. Raises
    :class:`ScopeUnsettled` when the scope cannot be decided: no stream is
    then made, and none started."""
    names = may_be_seen(granted)
    config.content_timeout_ms = setting("list_timeout_ms")
    stream = extension.CaptureStream(window_id, config)
    scope = decide(stream, names)
    config.capture_scope = bundles(scope)
    stream.update_config(config)
    return stream, scope


def authority_paths() -> List[Path]:
    """The files whose change may change who is protected: the policy file
    and the user's preference files (the index is named so that the folder is
    watched: a memory that appears is seen). Blocking (a directory listing)."""
    from backend.core import policy_file, preference_files

    where = preference_files.folder()
    paths = [*preference_files.memory_files(where), where / preference_files.INDEX]
    policy = policy_file.location()
    return [policy, *paths] if policy is not None else paths


async def follow_authorities(changed: Callable[[], None], following: Callable[[bool], None] = lambda now: None) -> None:
    """Call *changed* when the policy file or a preference file may have changed, until cancelled.
    *following* is told when the files begin and cease to be watched. Where the system cannot say
    (no kqueue) they are not followed (said), and this returns at once."""
    from backend.core import file_watch
    from backend.core.async_offload import call_off_loop

    if not file_watch.available():
        logger.warning("[CaptureScope] this system does not say when files change: a change of the policy "
                       "or of the forbidden apps reaches the capture scope at the next application event")
        return
    watch = await call_off_loop(lambda: file_watch.FileWatch(authority_paths()))
    following(True)
    try:
        while True:
            await file_watch.wait_readable(watch)
            if await call_off_loop(watch.drain):
                await call_off_loop(lambda: watch.set_paths(authority_paths()))
                changed()
    finally:
        following(False)
        await file_watch.close_off_loop(watch)


class ScopeKeeper:
    """Keeps one running stream's capture scope true (see the module)."""

    def __init__(self, stream: Any, applied: Scope, granted: Iterable[str] = ()) -> None:
        self._stream = stream
        self._applied = applied
        #: What the stream's owner was granted for its lifetime (see may_be_seen).
        self._granted = frozenset(granted)
        #: The stream's gate was shut here and no change has opened it since.
        self._held = False
        self._tasks: List[asyncio.Task] = []
        self._unsubscribe: Callable[[], None] = lambda: None
        self.followed = False                          # the authorities' files are watched
        self.failure = ""                              # why the last try failed ("" when it held)
        self.changes = 0                               # filter changes applied
        self._clock: Callable[[], float] = time.monotonic

    # -- lifecycle (on the loop) ---------------------------------------------

    def start(self) -> None:
        """Begin keeping the scope: one look at once (an application started
        since the scope was decided is judged now), then on every event."""
        from backend.core import desktop_watch

        due = asyncio.Event()                          # set: the scope may have changed
        kinds = {desktop_watch.APP_LAUNCHED, desktop_watch.APP_TERMINATED}

        def told(event: Any) -> None:
            if getattr(event, "kind", None) in kinds:
                due.set()

        self._unsubscribe = desktop_watch.get_desktop_watch().subscribe(told)
        loop = asyncio.get_running_loop()
        self._tasks = [loop.create_task(self._run(due), name="capture-scope-keeper"),
                       loop.create_task(self._follow_authorities(due), name="capture-scope-authorities")]

    async def stop(self) -> None:
        """Stop keeping it (the stream is stopped by its owner). A change in
        flight on a worker ends by itself, bounded by the policy's timeouts."""
        self._unsubscribe()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def status(self) -> Dict[str, Any]:
        return {"applications": len(self._applied), "bundles": bundles(self._applied), "held": self._held,
                "changes": self.changes, "failure": self.failure, "followed": self.followed}

    # -- what wakes it --------------------------------------------------------

    async def _follow_authorities(self, due: asyncio.Event) -> None:
        def following(now: bool) -> None:
            self.followed = now
        await follow_authorities(due.set, following)

    async def _run(self, due: asyncio.Event) -> None:
        from backend.core import recurring_failure
        from backend.core.async_offload import call_off_loop

        failures, ends = 0, None                       # ends: when the group being gathered is applied
        while True:
            retry_in: Optional[float] = None
            try:
                waits = await call_off_loop(self._settle, ends is None or self._clock() < ends)
                ends = self._group_ends(ends) if waits else None
                failures, self.failure = 0, ""
                retry_in = None if ends is None else max(0.0, ends - self._clock())
            except Exception as exc:  # noqa: BLE001 -- said and paced; the stream keeps no frame it should not
                failures += 1
                self.failure = str(exc)
                delay = recurring_failure.note(exc, site=SITE)
                # The first failure is tried again at once; later ones at the
                # policy's pace; with no pace declared, at the next event.
                retry_in = delay if (delay > 0 or failures == 1) else None
            await self._next(due, retry_in)

    def _group_ends(self, ends: Optional[float]) -> float:
        """Apps that start together are one change: ``filter_debounce_ms``
        after the first of them, however many follow."""
        return self._clock() + setting("filter_debounce_ms") / 1000.0 if ends is None else ends

    @staticmethod
    async def _next(due: asyncio.Event, retry_in: Optional[float]) -> None:
        """Until an event says the scope may have changed, or it is time to
        apply a group or (after a failure) to try again."""
        try:
            await asyncio.wait_for(due.wait(), timeout=retry_in)
        except asyncio.TimeoutError:
            pass
        due.clear()

    # -- the work (off the loop; one at a time, from _run) ----------------------

    def _hold(self) -> None:
        """Shut the stream's gate now: no frame is kept until a change is confirmed."""
        self._stream.quarantine()
        self._held = True

    def _settle(self, gathering: bool = False) -> bool:
        """Make the stream's scope true. *gathering*: a change that hides
        nothing is left for its group (True); one that must hide something is
        made at once. Raises :class:`ScopeUnsettled` when it cannot be -- with
        the gate shut whenever the applied scope is, or may be, wrong."""
        from backend.core import policy_file

        try:
            policy_file.refresh()
            names = may_be_seen(self._granted)
        except Exception as exc:  # noqa: BLE001 -- who may be seen cannot be read: nothing is kept
            self._hold()
            raise ScopeUnsettled(f"the policy cannot be read ({exc}): no frame is kept") from None
        if not all(permitted(bundle, names) for bundle in bundles(self._applied)):
            self._hold()                               # before anything slower: it is in the frames NOW
        wanted = decide(self._stream, names)
        if not self._held and (gathering or wanted == self._applied):
            return wanted != self._applied
        self._apply(wanted)
        return False

    def _apply(self, wanted: Scope) -> None:
        epoch = self._stream.set_scope(bundles(wanted), [], setting("update_timeout_ms"))
        if not epoch:
            self._held = True                          # the native gate shut when the change was asked for
            raise ScopeUnsettled(self._stream.last_error() or "the capture source did not take the new filter")
        self._applied, self._held = wanted, False
        self.changes += 1
        logger.info("[CaptureScope] the capture scope changed (epoch %d): %d applications", epoch, len(wanted))


__all__ = ["ALLOWLIST", "ANYTHING", "ANY_NAME", "Application", "EVERYTHING", "Scope", "ScopeKeeper", "ScopeUnsettled", "allow_list", "allowed",
           "authority_paths", "bundles", "decide", "follow_authorities", "may_be_seen", "permitted", "scoped_stream", "setting", "whole_desktop"]
