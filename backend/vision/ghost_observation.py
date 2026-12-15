"""
ghost_observation - one look at JARVIS's own display, for a reader that only watches: gated before anything reads it.

Ferrari PR2-5a (reports/ferrari-pr2-audit-2026-11-25.md §2a; the operator's
design of 2026-11-27). The O+V vision sensor reads JARVIS's GHOST display
only -- never the user's screen -- and only while JARVIS already streams it
for a task: :func:`ghost_sight.peek` and :func:`ghost_sight.changed_since`,
which never start a stream. What it is given is a :class:`VisualObservation`:
typed, bounded, marked untrusted, and checked twice before anything of the
frame goes on.

One observation (:meth:`Observer.observe`):

1. **Read, never start.** No stream: nothing (idle, no work). The same frame
   as last time (``(generation, seq)``): nothing, in O(1). A frame still
   changing (a newer one within ``settle_quiet_s``): nothing yet -- a
   half-drawn frame is never read.
2. **Stage 1, before any OCR:** the one screen gate
   (``backend.core.frame_gate``) as caller ``vision_sensor`` -- the policy's
   strictest profile: a password field, secure entry, a sensitive app, a
   window whose controls cannot be read in full. The frame's mark is taken
   before the window is read and again after (TOCTOU): a frame that changed
   meanwhile is refused. Refused: no OCR, nothing on disk, nothing for a
   model.
3. **Stage 2, in memory:** OCR of the frame (no file) and the window's
   control text, through ``egress_redactor.redact_text(spoken=True)``. Any
   secret found: the pixels are dropped (not kept, not for a model:
   ``ocr_secret_detected``) and, by the policy, the text with them.
4. **Kept, privately:** a clean frame is written to the retention folder
   (0700) as a 0600 file created exclusive and renamed into place -- never a
   moment readable by others -- under the policy's count, size and age bounds.

Everything that touches the window, the pixels or the disk runs off the event
loop (``async_offload.call_off_loop``); concurrent asks for the same frame
share one pass (single flight); the frame's pixels are let go of once
encoded, before OCR runs. Every refusal is a closed reason (``frame_gate.Reason``): never a window
title, a label or text.

Settings: ``vision_egress.observation`` in ``brain_selection_policy.yaml``.
Not declared, or malformed: nothing is observed (``policy_unreadable``).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import io
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Mapping, Optional, Tuple

from backend.core.frame_gate import FrameFacts, MaskGateVerdict, Reason, evaluate_frame_egress

logger = logging.getLogger(__name__)

#: Who this reader is to the screen gate: the policy names its checks.
CALLER = "vision_sensor"
TRUST_LEVEL = "untrusted_screen_observation"
_TMP_SUFFIX = ".tmp"


@dataclass(frozen=True)
class Window:
    """The window on JARVIS's display the frame is of: its app's process, its
    window id, its app's bundle id, and where it is (*frame*: global points
    ``(x, y, w, h)``). Only this window's part of the frame is read: a frame
    of the display may hold other windows, and each is gated on its own."""
    pid: int
    window_id: Optional[int]
    bundle_id: Optional[str]
    frame: Optional[Tuple[float, float, float, float]] = None
    #: Another window on the display overlaps it: its part of the frame would
    #: show that window's pixels too, which this window's gate never saw.
    covered: bool = False


@dataclass(frozen=True)
class Settings:
    display_scope: str
    settle_quiet_s: float
    settle_first_ask_s: float
    ax_timeout_s: float
    text_max_chars: int
    drop_text_on_secret_hit: bool
    max_files: int
    max_total_bytes: int
    ttl_s: float


@dataclass(frozen=True)
class VisualObservation:
    """One look at JARVIS's display, as a reader that only watches is given
    it. ``verdict.allowed`` False: the frame was refused, and nothing of it
    went on (``text`` empty, nothing kept, not for a model)."""
    __slots__ = ("trust_level", "verdict", "display_id", "stream_generation", "content_seq",
                 "settled_signature", "window_id", "bundle_id", "at", "text", "text_redacted",
                 "retained_frame_path", "retained_text_path", "tier2_eligible")
    trust_level: str
    verdict: MaskGateVerdict
    display_id: int
    stream_generation: int
    content_seq: int
    settled_signature: Tuple[int, int]
    window_id: Optional[int]
    bundle_id: Optional[str]
    at: float
    text: str
    text_redacted: bool
    retained_frame_path: Optional[str]
    retained_text_path: Optional[str]          # the redacted text kept beside the frame (0600), for a reader elsewhere
    tier2_eligible: bool


class ObservationUnavailable(RuntimeError):
    """The policy does not say how to observe (said why)."""


def _positive(value: Any, what: str, *, zero_ok: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ObservationUnavailable(f"{what} is not a number")
    if value < 0 or (value == 0 and not zero_ok):
        raise ObservationUnavailable(f"{what} is not positive")
    return float(value)


def settings() -> Settings:
    """The policy's ``vision_egress.observation``. Raises
    :class:`ObservationUnavailable` on anything missing or malformed."""
    from backend.core import policy_file

    declared = (policy_file.section("vision_egress") or {}).get("observation")
    if not isinstance(declared, Mapping):
        raise ObservationUnavailable("vision_egress.observation is not in the policy")
    keep = declared.get("retention")
    if not isinstance(keep, Mapping):
        raise ObservationUnavailable("vision_egress.observation.retention is not in the policy")
    scope = declared.get("display_scope")
    if scope != "ghost_only":
        raise ObservationUnavailable(f"display_scope {scope!r} is not one this reader can keep to")
    drop = declared.get("drop_text_on_secret_hit")
    if not isinstance(drop, bool):
        raise ObservationUnavailable("drop_text_on_secret_hit is not yes or no")
    return Settings(
        display_scope=scope,
        settle_quiet_s=_positive(declared.get("settle_quiet_s"), "settle_quiet_s"),
        settle_first_ask_s=_positive(declared.get("settle_first_ask_s"), "settle_first_ask_s"),
        ax_timeout_s=_positive(declared.get("ax_timeout_s"), "ax_timeout_s"),
        text_max_chars=int(_positive(declared.get("text_max_chars"), "text_max_chars")),
        drop_text_on_secret_hit=drop,
        max_files=int(_positive(keep.get("max_files"), "retention.max_files")),
        max_total_bytes=int(_positive(keep.get("max_total_bytes"), "retention.max_total_bytes")),
        ttl_s=_positive(keep.get("ttl_s"), "retention.ttl_s"),
    )


# ------------------------------------------------------------------ retention
class RetentionRing:
    """Clean frames kept on disk, privately and bounded. The folder is 0700;
    each file is created 0600 and exclusive under a temporary name and renamed
    into place, so no file is ever readable by others, not even for a moment.
    Bounded by count, total size and age (oldest out first); files left
    half-written by a crash are removed when the ring is opened."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def _prepare(self) -> None:
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def sweep_orphans(self) -> int:
        """Remove what a crash left half-written. Returns how many."""
        self._prepare()
        gone = 0
        for path in self.root.glob(f"*{_TMP_SUFFIX}"):
            try:
                path.unlink()
                gone += 1
            except FileNotFoundError:
                pass
        return gone

    def write(self, data: bytes, name: str, bounds: Settings, *, now: Optional[float] = None) -> Path:
        """Keep *data* as *name* (0600), then hold the ring to *bounds*."""
        self._prepare()
        final = self.root / name
        temporary = self.root / f"{name}.{os.getpid()}{_TMP_SUFFIX}"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(temporary, final)
        except BaseException:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise
        self.evict(bounds, now=now)
        return final

    def evict(self, bounds: Settings, *, now: Optional[float] = None) -> int:
        """Hold the ring to *bounds*: drop what is too old, then the oldest
        until the count and the size fit. Returns how many were removed."""
        now = time.time() if now is None else now
        kept = []
        for path in self.root.iterdir():
            if path.name.endswith(_TMP_SUFFIX) or not path.is_file():
                continue
            stat = path.stat()
            kept.append((stat.st_mtime, stat.st_size, path))
        kept.sort()
        removed = 0
        total = sum(size for _, size, _ in kept)
        while kept and (now - kept[0][0] > bounds.ttl_s or len(kept) > bounds.max_files
                        or total > bounds.max_total_bytes):
            _, size, path = kept.pop(0)
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            total -= size
            removed += 1
        return removed


def default_retention_root() -> Path:
    return Path(state_dirs.get().data_dir) / "vision" / "observations"


# ------------------------------------------------------------------ the window's controls
async def _ax_view(window: Window, timeout_s: float) -> Optional[Mapping[str, Any]]:
    """The worker's reading of the window's controls (``ax_view``), bounded
    to *window*'s id; None when it cannot be read."""
    return await read_ax_view(window.pid, window.window_id, timeout_s)


async def read_ax_view(pid: int, window_id: Optional[int], timeout_s: float) -> Optional[Mapping[str, Any]]:
    """The worker's reading of a window's controls (``ax_view``) by its app's *pid*, bounded to
    *window_id* when known; None when it cannot be read (a fact the screen gate refuses on)."""
    from backend.ghost_hands.silent_actuator import SilentActuator

    request = {"cmd": "ax_view", "pid": int(pid)}
    if window_id is not None:
        request["window_id"] = int(window_id)
    try:
        return await asyncio.wait_for(SilentActuator.get_instance().request(request, timeout=timeout_s),
                                      timeout=timeout_s)
    except Exception:  # noqa: BLE001 -- unreadable is a fact the gate refuses on
        logger.debug("[GhostObservation] the window's controls could not be read", exc_info=True)
        return None


def read_secure_input() -> Any:
    """Whether an app holds secure input now (``secure_input.read``). Blocking: off the loop."""
    from backend.core import secure_input
    return secure_input.read()


_secure_input = read_secure_input


def _control_text(view: Optional[Mapping[str, Any]]) -> str:
    """The window's control labels and values, never a secure field's."""
    if not isinstance(view, Mapping):
        return ""
    said = []
    for element in view.get("elements") or ():
        if not isinstance(element, Mapping) or element.get("secure"):
            continue
        for key in ("label", "value"):
            if isinstance(element.get(key), str) and element[key].strip():
                said.append(element[key].strip())
    return "\n".join(said)


def _encode_png(pixels: Any) -> bytes:
    from PIL import Image
    buffer = io.BytesIO()
    Image.fromarray(pixels).save(buffer, format="PNG")
    return buffer.getvalue()


def _ocr(png: bytes) -> str:
    from backend.vision.ocr_adapter import recognize_image_bytes
    return recognize_image_bytes(png)


def _redact(text: str) -> Tuple[str, bool]:
    """*text* scrubbed (spoken tier too); True when anything was found."""
    from backend.core.redaction.egress_redactor import redact_text
    scrubbed, report = redact_text(text, spoken=True)
    return scrubbed, not report.clean


# ------------------------------------------------------------------ the observer
class Observer:
    """Observations of JARVIS's display for one process. The readers it
    depends on are parameters (tests stand them in); by default they are the
    real ones."""

    def __init__(self, *, retention: Optional[RetentionRing] = None,
                 ax_view: Callable[[Window, float], Awaitable[Optional[Mapping[str, Any]]]] = _ax_view,
                 secure_input: Callable[[], Any] = _secure_input,
                 encode: Callable[[Any], bytes] = _encode_png,
                 ocr: Callable[[bytes], str] = _ocr,
                 redact: Callable[[str], Tuple[str, bool]] = _redact) -> None:
        self._retention = retention
        self._ax_view, self._secure_input = ax_view, secure_input
        self._encode, self._ocr, self._redact = encode, ocr, redact
        self._in_flight: Dict[Tuple[Any, ...], "asyncio.Task[Optional[VisualObservation]]"] = {}
        self._swept = False

    def _ring(self) -> RetentionRing:
        if self._retention is None:
            self._retention = RetentionRing(default_retention_root())
        return self._retention

    async def observe(self, display_id: int, window: Window, *,
                      after: Optional[Tuple[int, int]] = None) -> Optional[VisualObservation]:
        """One observation of *display_id*'s current frame, or None when there
        is nothing to observe: no stream running, the frame *after* names
        (already seen), or a frame still changing. Concurrent asks for the
        same frame share one pass."""
        from backend.core import ghost_sight

        try:
            bounds = settings()
        except ObservationUnavailable as exc:
            logger.warning("[GhostObservation] %s: nothing observed (%s)", Reason.POLICY.value, exc)
            return None
        try:
            sight = ghost_sight.peek(display_id, encode=False)
        except ghost_sight.SightUnavailable:
            return None
        if sight is None:
            return None
        mark = (sight.generation, sight.seq)
        if after is not None and mark == tuple(after):
            return None
        key = (CALLER, int(display_id), window.window_id, *mark)
        running = self._in_flight.get(key)
        if running is None:
            running = asyncio.ensure_future(self._observe(display_id, window, sight, mark, bounds))
            self._in_flight[key] = running
            running.add_done_callback(lambda _t, k=key: self._in_flight.pop(k, None))
        del sight
        return await asyncio.shield(running)

    async def _settled(self, display_id: int, at: float, bounds: Settings) -> bool:
        """No newer frame within ``settle_quiet_s``: the picture has stopped changing (``ghost_sight.settled``)."""
        from backend.core import ghost_sight
        return await ghost_sight.settled(display_id, at, quiet_s=bounds.settle_quiet_s,
                                         first_ask_s=bounds.settle_first_ask_s)

    def _mark_now(self, display_id: int) -> Optional[Tuple[int, int]]:
        from backend.core import ghost_sight
        try:
            again = ghost_sight.peek(display_id, encode=False)
        except ghost_sight.SightUnavailable:
            return None
        return None if again is None else (again.generation, again.seq)

    def _refused(self, verdict: MaskGateVerdict, display_id: int, window: Window, mark: Tuple[int, int],
                 at: float) -> VisualObservation:
        logger.info("[GhostObservation] frame refused: %s", verdict.reason.value)
        return VisualObservation(TRUST_LEVEL, verdict, int(display_id), mark[0], mark[1], mark, window.window_id,
                                 window.bundle_id, at, "", False, None, None, False)

    @staticmethod
    def _said_by_reader(reason: Reason, detail: str) -> MaskGateVerdict:
        """A refusal this reader says itself (not one of the gate's checks), in
        the gate's own closed vocabulary and under its caller's profile."""
        from backend.core.frame_gate import profile_of
        try:
            profile, checks = profile_of(CALLER)
        except Exception:  # noqa: BLE001 -- the gate's policy unreadable: said as that
            return MaskGateVerdict(False, Reason.POLICY, CALLER, "", (), "the screen gate's policy is unreadable")
        return MaskGateVerdict(False, reason, CALLER, profile, tuple(checks), detail)

    @staticmethod
    def _window_part(display_id: int, window: Window, pixels: Any) -> Optional[Any]:
        """*window*'s part of the display's frame (*pixels*), cut by where it
        is on the display and the capture's own size; None when it is not in
        the frame (no place known, the display's place unknown, or off it)."""
        from backend.core import ghost_sight
        from backend.core.ghost_geometry import OutsideGhost, box_in_capture

        if window.frame is None or pixels is None or getattr(pixels, "ndim", 0) < 2:
            return None
        try:
            geometry = ghost_sight.geometry_of(display_id)
        except ghost_sight.SightUnavailable:
            return None
        if geometry is None:
            return None
        height, width = int(pixels.shape[0]), int(pixels.shape[1])
        try:
            left, top, right, bottom = box_in_capture(geometry, tuple(window.frame), width, height)
        except (OutsideGhost, TypeError, ValueError):
            return None
        part = pixels[top:bottom, left:right]
        return part if part.size else None

    @staticmethod
    def _shared_frame(display_id: int, window: Window, mark: Tuple[int, int]) -> Dict[Any, Any]:
        """What every reader of this frame of this window shares
        (``ghost_watch_ladder.MEMO``: the watch reads the same window's
        controls for the same frame); a private dict when the ladder's policy
        cannot be read."""
        from backend.core import ghost_watch_ladder as ladder
        try:
            limit = ladder.settings().memo_max
        except Exception:  # noqa: BLE001 -- no shared memo: this pass reads alone
            return {}
        key = window.window_id if window.window_id is not None else f"pid{int(window.pid)}"
        return ladder.MEMO.of((int(display_id), key, int(mark[0]), int(mark[1])), limit)

    async def _observe(self, display_id: int, window: Window, sight: Any, mark: Tuple[int, int],
                       bounds: Settings) -> Optional[VisualObservation]:
        from backend.core.async_offload import call_off_loop

        pixels, at = sight.pixels, float(sight.at)
        del sight
        if not await self._settled(display_id, at, bounds):
            return None
        # Only this window's part of the frame: the display may show others,
        # and each is gated on its own before anything of it is read.
        if window.covered:
            return self._refused(self._said_by_reader(Reason.WINDOW_COVERED, "another window overlaps it"),
                                 display_id, window, mark, at)
        pixels = self._window_part(display_id, window, pixels)
        if pixels is None:
            return self._refused(self._said_by_reader(Reason.WINDOW_NOT_SHOWN, "the window is not in the frame"),
                                 display_id, window, mark, at)
        # Stage 1: the gate, with the frame's mark before and after the window is read.
        shared = self._shared_frame(display_id, window, mark)
        if "ax_view" not in shared:
            shared["ax_view"] = await self._ax_view(window, bounds.ax_timeout_s)
        view = shared["ax_view"]
        secure = await call_off_loop(self._secure_input)
        facts = FrameFacts(images=None, ax_view=view, secure_input=secure, bundle_id=window.bundle_id,
                           mark_before=mark, mark_after=self._mark_now(display_id))
        verdict = evaluate_frame_egress(CALLER, facts)
        if not verdict.allowed:
            return self._refused(verdict, display_id, window, mark, at)
        # Stage 2: OCR in memory, the window's text, the redactor.
        png = await call_off_loop(self._encode, pixels)
        pixels = None          # the frame's pixels are let go of before OCR runs: only the PNG is read
        seen = await call_off_loop(self._ocr, png)
        text, secret = await call_off_loop(self._redact, "\n".join(t for t in (seen, _control_text(view)) if t))
        text = text[: bounds.text_max_chars]
        if secret:
            logger.info("[GhostObservation] frame dropped: %s", Reason.OCR_SECRET.value)
            dropped = MaskGateVerdict(False, Reason.OCR_SECRET, CALLER, verdict.profile,
                                      verdict.evaluated_checks, "the frame's text held a secret")
            return VisualObservation(TRUST_LEVEL, dropped, int(display_id), mark[0], mark[1], mark,
                                     window.window_id, window.bundle_id, at,
                                     "" if bounds.drop_text_on_secret_hit else text, True, None, None, False)
        # Kept: a clean frame, privately.
        ring = self._ring()
        if not self._swept:
            await call_off_loop(ring.sweep_orphans)
            self._swept = True
        stem = f"{int(display_id)}-{window.window_id if window.window_id is not None else 'p' + str(int(window.pid))}" \
               f"-{mark[0]}-{mark[1]}-{int(at * 1000)}"
        kept = await call_off_loop(ring.write, png, f"{stem}.png", bounds)
        # The redacted text beside it, the same way (0600, exclusive, renamed
        # into place): what a reader in another process reads.
        said = await call_off_loop(ring.write, text.encode("utf-8"), f"{stem}.txt", bounds) if text else None
        return VisualObservation(TRUST_LEVEL, verdict, int(display_id), mark[0], mark[1], mark,
                                 window.window_id, window.bundle_id, at, text, False, str(kept),
                                 str(said) if said is not None else None, True)


__all__ = ["CALLER", "Observer", "ObservationUnavailable", "RetentionRing", "Settings", "TRUST_LEVEL",
           "VisualObservation", "Window", "default_retention_root", "read_ax_view", "read_secure_input", "settings"]
