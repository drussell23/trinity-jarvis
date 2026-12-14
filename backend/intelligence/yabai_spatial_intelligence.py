#!/usr/bin/env python3
"""
Yabai Spatial Intelligence Engine
==================================

24/7 workspace monitoring and spatial pattern learning using Yabai window manager.

This module provides:
- Real-time Space/Desktop monitoring
- Window position and focus tracking
- App usage pattern detection
- Cross-workspace behavioral analysis
- Spatial intelligence for UAE + SAI integration

Features:
- Monitors all macOS Spaces continuously
- Tracks app locations and movements
- Detects workflow patterns
- Learns Space-specific behaviors

Author: JARVIS Contributors
Date: October 2025
Version: 1.0.0 - 24/7 Spatial Intelligence
"""

import asyncio
import logging
import os
import subprocess
import json
import time
from datetime import datetime
from typing import Dict, List, Optional, Any, Tuple, Callable
from dataclasses import dataclass, asdict
from collections import defaultdict, deque
from pathlib import Path
from enum import Enum
import calendar

logger = logging.getLogger(__name__)


# ============================================================================
# Event System
# ============================================================================

class YabaiEventType(Enum):
    """Yabai event types for event-driven monitoring"""
    SPACE_CHANGED = "space_changed"
    WINDOW_FOCUSED = "window_focused"
    WINDOW_CREATED = "window_created"
    WINDOW_DESTROYED = "window_destroyed"
    WINDOW_MOVED = "window_moved"
    WINDOW_RESIZED = "window_resized"
    WINDOW_MINIMIZED = "window_minimized"
    WINDOW_DEMINIMIZED = "window_deminimized"
    APP_LAUNCHED = "app_launched"
    APP_TERMINATED = "app_terminated"
    DISPLAY_CHANGED = "display_changed"
    MISSION_CONTROL_ENTER = "mission_control_enter"
    MISSION_CONTROL_EXIT = "mission_control_exit"


@dataclass
class YabaiEvent:
    """Event data from Yabai -- every field a listener reads (2026-11-17: the
    system event monitor read ``space_index`` and ``title``, which no event
    had: 18 space changes and 2 window focuses raised in one session)."""
    event_type: YabaiEventType
    timestamp: float
    space_id: Optional[int]
    window_id: Optional[int]
    app_name: Optional[str]
    metadata: Dict[str, Any]
    #: The Space's position (Mission Control's numbering) of ``space_id``,
    #: when the event concerns a Space and yabai reported it.
    space_index: Optional[int] = None
    #: The window's title, when the event concerns a window.
    title: Optional[str] = None


# ============================================================================
# Data Models
# ============================================================================

@dataclass
class WindowInfo:
    """Information about a window"""
    window_id: int
    app_name: str
    title: str
    frame: Dict[str, float]  # {x, y, w, h}
    is_focused: bool
    is_fullscreen: bool
    space_id: int
    stack_index: int

@dataclass
class SpaceInfo:
    """Information about a Space/Desktop"""
    space_id: int
    space_index: int
    space_label: Optional[str]
    is_visible: bool
    is_native_fullscreen: bool
    windows: List[WindowInfo]
    focused_window: Optional[WindowInfo]


@dataclass
class AppUsageSession:
    """Tracks an app usage session"""
    app_name: str
    space_id: int
    start_time: float
    end_time: Optional[float]
    duration: Optional[float]
    window_title: str
    focus_count: int


@dataclass
class SpaceTransition:
    """Records a Space transition"""
    from_space_id: int
    to_space_id: int
    trigger_app: Optional[str]
    timestamp: float
    hour_of_day: int
    day_of_week: int


# ============================================================================
# Yabai Spatial Intelligence Engine
# ============================================================================

class YabaiSpatialIntelligence:
    """
    24/7 Spatial intelligence engine using Yabai

    Continuously monitors:
    - All Spaces/Desktops
    - Window positions and movements
    - App focus and usage patterns
    - Workspace transitions
    - Behavioral patterns
    """

    def __init__(
        self,
        monitoring_interval: float = 5.0,  # Match SAI interval
        enable_24_7_mode: bool = True
    ):
        """
        Initialize Yabai Spatial Intelligence

        Args:
            monitoring_interval: Monitoring interval in seconds
            enable_24_7_mode: Enable continuous 24/7 monitoring
        """
        self.monitoring_interval = monitoring_interval
        self.enable_24_7_mode = enable_24_7_mode

        # State tracking
        self.is_monitoring = False
        self.monitoring_task: Optional[asyncio.Task] = None

        # Current state
        self.current_spaces: Dict[int, SpaceInfo] = {}
        self.current_focused_space: Optional[int] = None
        self.previous_focused_space: Optional[int] = None

        # App usage tracking
        self.active_sessions: Dict[str, AppUsageSession] = {}
        self.session_history: deque = deque(maxlen=1000)

        # Space transition tracking
        self.space_transition_history: deque = deque(maxlen=500)

        # Event-driven architecture (Phase 2)
        self.event_listeners: Dict[YabaiEventType, List[Callable]] = defaultdict(list)
        self.event_queue: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self.event_processing_task: Optional[asyncio.Task] = None
        self.event_history: deque = deque(maxlen=2000)

        # Window state tracking for event detection
        self.previous_window_state: Dict[int, Dict] = {}
        self.previous_app_list: set = set()

        # Metrics
        self.metrics = {
            'total_space_changes': 0,
            'total_app_switches': 0,
            'total_sessions_tracked': 0,
            'spaces_monitored': 0,
            'windows_tracked': 0,
            'monitoring_cycles': 0,
            'events_processed': 0,
            'events_emitted': 0
        }

        # =====================================================================
        # ROOT CAUSE FIX v12.0.0: Non-Blocking Yabai Check in Constructor
        # =====================================================================
        # PROBLEM: subprocess.run() in __init__ blocks event loop for up to 2s
        # - During startup, this adds to total initialization time
        # - Can cause cascade blocking with other components
        #
        # SOLUTION: Use cached quick check from yabai_space_detector
        # - Returns cached result instantly if available
        # - Only runs subprocess if cache is invalid (with short timeout)
        # =====================================================================
        # Whether yabai answers is read when asked (``yabai_available``), and
        # monitoring follows it (``start_monitoring``): it was decided once,
        # here, so a yabai started after boot was never monitored.
        self._monitoring_wanted = False
        #: Did yabai answer when last asked (None: not yet asked)? Asked off
        #: the loop (``refresh_yabai_available``) and told by the yabai watch
        #: (``_follow_yabai``); never asked on the loop. Asked here, the look
        #: held the loop 0.94 s while the agentic runner started (2026-11-25
        #: 22:20:36.5 -> 37.5).
        self._yabai_answers: Optional[bool] = None
        self._yabai_asked_at = 0.0
        self._yabai_refresh: Optional[asyncio.Task] = None

        logger.info("[YABAI-SI] Yabai Spatial Intelligence initialized")
        logger.info(f"[YABAI-SI] 24/7 mode: {self.enable_24_7_mode}")
        logger.info(f"[YABAI-SI] Monitoring interval: {self.monitoring_interval}s")
        logger.info(f"[YABAI-SI] Event-driven architecture: ENABLED")

    @property
    def yabai_available(self) -> bool:
        """Does yabai answer? On the event loop: as last asked -- a look
        older than desktop truth's own ``health_ttl_s`` is asked again in the
        background (``refresh_yabai_available``), never on the loop. Off any
        loop (a thread of its own): asked now."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return self._check_yabai_fast()
        self._refresh_when_stale()
        return bool(self._yabai_answers)

    def _note_yabai(self, answers: bool) -> bool:
        self._yabai_answers = bool(answers)
        self._yabai_asked_at = time.monotonic()
        return self._yabai_answers

    def _refresh_when_stale(self) -> None:
        """Ask yabai again, in the background, when the last answer is older
        than desktop truth's ``health_ttl_s`` (one ask at a time)."""
        try:
            from backend.core.desktop_truth import health_ttl_s
            fresh = self._yabai_answers is not None and time.monotonic() - self._yabai_asked_at < health_ttl_s()
            if fresh or (self._yabai_refresh is not None and not self._yabai_refresh.done()):
                return
            self._yabai_refresh = asyncio.ensure_future(self.refresh_yabai_available())
        except Exception as e:  # noqa: BLE001 -- the last answer stands
            logger.debug(f"[YABAI-SI] background yabai look not started: {e}")

    async def refresh_yabai_available(self) -> bool:
        """Does yabai answer now? Desktop truth's async look (``yabai_health``:
        the socket and PATH looked at off the loop). NEVER raises."""
        try:
            from backend.core.desktop_truth import yabai_health
            return self._note_yabai((await yabai_health()).available)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[YABAI-SI] yabai look failed: {e}")
            return self._note_yabai(False)

    def _check_yabai_fast(self) -> bool:
        """Does yabai answer? Desktop truth's look at its socket (bounded,
        starts nothing), for a caller on a thread of its own -- never the
        event loop (PATH can be a slow disk). An installed binary is not an
        answer: the fallback here counted one as available."""
        try:
            from backend.core.desktop_truth import yabai_health_sync
            return self._note_yabai(yabai_health_sync().available)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"[YABAI-SI] Fast check failed: {e}")
            return self._note_yabai(False)


    # ========================================================================
    # Event System Methods (Phase 2)
    # ========================================================================

    def register_event_listener(self, event_type: YabaiEventType, callback: Callable):
        """
        Register a callback for specific event types

        Args:
            event_type: Type of event to listen for
            callback: Async function to call when event occurs
        """
        self.event_listeners[event_type].append(callback)
        logger.info(f"[YABAI-SI] Registered listener for {event_type.value}")

    def unregister_event_listener(self, event_type: YabaiEventType, callback: Callable):
        """Remove an event listener"""
        if callback in self.event_listeners[event_type]:
            self.event_listeners[event_type].remove(callback)
            logger.info(f"[YABAI-SI] Unregistered listener for {event_type.value}")

    async def _emit_event(self, event: YabaiEvent):
        """Emit an event to all registered listeners"""
        try:
            # Add to event queue
            await self.event_queue.put(event)
            self.event_history.append(event)
            self.metrics['events_emitted'] += 1

            logger.debug(f"[YABAI-SI] Event emitted: {event.event_type.value}")
        except asyncio.QueueFull:
            logger.warning(f"[YABAI-SI] Event queue full, dropping event: {event.event_type.value}")

    async def _process_events(self):
        """Process events from the queue"""
        logger.info("[YABAI-SI] Event processing task started")

        while self.is_monitoring:
            try:
                # Get event from queue with timeout
                event = await asyncio.wait_for(self.event_queue.get(), timeout=1.0)

                # Call all registered listeners for this event type
                listeners = self.event_listeners.get(event.event_type, [])
                for listener in listeners:
                    try:
                        if asyncio.iscoroutinefunction(listener):
                            await listener(event)
                        else:
                            listener(event)
                    except Exception as e:
                        logger.error(f"[YABAI-SI] Error in event listener: {e}", exc_info=True)

                self.metrics['events_processed'] += 1

            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[YABAI-SI] Error processing event: {e}", exc_info=True)

    def _space_index(self, space_id: Optional[int]) -> Optional[int]:
        """The Mission Control position of *space_id*, from the last read."""
        space = self.current_spaces.get(space_id) if space_id is not None else None
        return space.space_index if space is not None else None

    async def _detect_and_emit_events(self):
        """Detect changes and emit appropriate events"""
        try:
            # Detect space changes
            if self.current_focused_space != self.previous_focused_space:
                if self.previous_focused_space is not None:
                    event = YabaiEvent(
                        event_type=YabaiEventType.SPACE_CHANGED,
                        timestamp=time.time(),
                        space_id=self.current_focused_space,
                        window_id=None,
                        app_name=None,
                        metadata={
                            'from_space': self.previous_focused_space,
                            'to_space': self.current_focused_space
                        },
                        space_index=self._space_index(self.current_focused_space),
                    )
                    await self._emit_event(event)

            # Detect window focus changes
            current_focused = self._get_current_focused_window()
            if current_focused:
                event = YabaiEvent(
                    event_type=YabaiEventType.WINDOW_FOCUSED,
                    timestamp=time.time(),
                    space_id=current_focused.space_id,
                    window_id=current_focused.window_id,
                    app_name=current_focused.app_name,
                    metadata={'title': current_focused.title},
                    space_index=self._space_index(current_focused.space_id),
                    title=current_focused.title,
                )
                await self._emit_event(event)

            # Detect app launches/terminations
            await self._detect_app_events()

            # Detect window state changes
            await self._detect_window_events()

        except Exception as e:
            logger.error(f"[YABAI-SI] Error detecting events: {e}", exc_info=True)

    async def _detect_app_events(self):
        """Detect app launch and termination events"""
        current_apps = set(win.app_name for space in self.current_spaces.values() for win in space.windows)

        # Detect launches
        new_apps = current_apps - self.previous_app_list
        for app_name in new_apps:
            event = YabaiEvent(
                event_type=YabaiEventType.APP_LAUNCHED,
                timestamp=time.time(),
                space_id=None,
                window_id=None,
                app_name=app_name,
                metadata={}
            )
            await self._emit_event(event)

        # Detect terminations
        terminated_apps = self.previous_app_list - current_apps
        for app_name in terminated_apps:
            event = YabaiEvent(
                event_type=YabaiEventType.APP_TERMINATED,
                timestamp=time.time(),
                space_id=None,
                window_id=None,
                app_name=app_name,
                metadata={}
            )
            await self._emit_event(event)

        self.previous_app_list = current_apps

    async def _detect_window_events(self):
        """Detect window creation, destruction, moves, and resizes"""
        current_windows = {}
        for space in self.current_spaces.values():
            for win in space.windows:
                current_windows[win.window_id] = {
                    'app': win.app_name,
                    'space': win.space_id,
                    'frame': win.frame,
                    'fullscreen': win.is_fullscreen,
                    'title': win.title,
                }

        # Detect new windows
        new_window_ids = set(current_windows.keys()) - set(self.previous_window_state.keys())
        for win_id in new_window_ids:
            win_data = current_windows[win_id]
            event = YabaiEvent(
                event_type=YabaiEventType.WINDOW_CREATED,
                timestamp=time.time(),
                space_id=win_data['space'],
                window_id=win_id,
                app_name=win_data['app'],
                metadata={'frame': win_data['frame']},
                space_index=self._space_index(win_data['space']),
                title=win_data.get('title'),
            )
            await self._emit_event(event)

        # Detect destroyed windows
        destroyed_ids = set(self.previous_window_state.keys()) - set(current_windows.keys())
        for win_id in destroyed_ids:
            prev_data = self.previous_window_state[win_id]
            event = YabaiEvent(
                event_type=YabaiEventType.WINDOW_DESTROYED,
                timestamp=time.time(),
                space_id=prev_data['space'],
                window_id=win_id,
                app_name=prev_data['app'],
                metadata={},
                title=prev_data.get('title'),
            )
            await self._emit_event(event)

        # Detect moves and resizes
        for win_id in set(current_windows.keys()) & set(self.previous_window_state.keys()):
            curr = current_windows[win_id]
            prev = self.previous_window_state[win_id]

            # Check if moved to different space
            if curr['space'] != prev['space']:
                event = YabaiEvent(
                    event_type=YabaiEventType.WINDOW_MOVED,
                    timestamp=time.time(),
                    space_id=curr['space'],
                    window_id=win_id,
                    app_name=curr['app'],
                    metadata={
                        'from_space': prev['space'],
                        'to_space': curr['space']
                    },
                    space_index=self._space_index(curr['space']),
                    title=curr.get('title'),
                )
                await self._emit_event(event)

            # Check if resized
            if curr['frame'] != prev['frame']:
                event = YabaiEvent(
                    event_type=YabaiEventType.WINDOW_RESIZED,
                    timestamp=time.time(),
                    space_id=curr['space'],
                    window_id=win_id,
                    app_name=curr['app'],
                    metadata={
                        'old_frame': prev['frame'],
                        'new_frame': curr['frame']
                    },
                    space_index=self._space_index(curr['space']),
                    title=curr.get('title'),
                )
                await self._emit_event(event)

        self.previous_window_state = current_windows

    def _get_current_focused_window(self) -> Optional[WindowInfo]:
        """Get currently focused window"""
        if self.current_focused_space and self.current_focused_space in self.current_spaces:
            space = self.current_spaces[self.current_focused_space]
            return space.focused_window
        return None

    # ========================================================================
    # Monitoring Methods
    # ========================================================================

    async def start_monitoring(self):
        """Start 24/7 spatial monitoring with event-driven architecture -- now
        if yabai answers, else the moment it does (``yabai_service``'s one
        watch); paused while yabai is gone, resumed when it is back. That yabai
        is not running is said once, by the watch (2026-11-25: an ERROR here,
        and monitoring never started for a yabai started later)."""
        if self._monitoring_wanted:
            return
        self._monitoring_wanted = True
        from backend.core import yabai_service

        await yabai_service.subscribe(self._follow_yabai)

    async def _follow_yabai(self, status) -> None:
        """One state of yabai, from the watch: monitor while it answers."""
        self._note_yabai(status.available)
        if not self._monitoring_wanted:
            return
        if status.available and not self.is_monitoring:
            await self._begin_monitoring()
        elif not status.available and self.is_monitoring:
            logger.info("[YABAI-SI] yabai stopped answering: spatial monitoring paused until it is back")
            await self._halt_monitoring()

    async def _begin_monitoring(self):
        logger.info("[YABAI-SI] Starting 24/7 spatial monitoring...")
        self.is_monitoring = True

        # Initial scan
        await self._scan_workspace()

        # Start event processing task
        self.event_processing_task = asyncio.create_task(self._process_events())

        # Start continuous monitoring
        self.monitoring_task = asyncio.create_task(self._monitoring_loop())

        logger.info("[YABAI-SI] ✅ 24/7 spatial monitoring active (event-driven)")
        logger.info(f"[YABAI-SI] ✅ Event processing task active")

    async def stop_monitoring(self):
        """Stop spatial monitoring and event processing (and stop following yabai)."""
        if self._monitoring_wanted:
            self._monitoring_wanted = False
            from backend.core import yabai_service
            yabai_service.unsubscribe(self._follow_yabai)
        await self._halt_monitoring()

    async def _halt_monitoring(self):
        if not self.is_monitoring:
            return

        logger.info("[YABAI-SI] Stopping spatial monitoring...")
        self.is_monitoring = False

        # Cancel event processing task
        if self.event_processing_task:
            self.event_processing_task.cancel()
            try:
                await self.event_processing_task
            except asyncio.CancelledError:
                pass

        # Cancel monitoring task
        if self.monitoring_task:
            self.monitoring_task.cancel()
            try:
                await self.monitoring_task
            except asyncio.CancelledError:
                pass

        # Close any active sessions
        await self._close_all_sessions()

        logger.info("[YABAI-SI] ✅ Spatial monitoring stopped")
        logger.info(f"[YABAI-SI] ✅ Event processing stopped (processed {self.metrics['events_processed']} events)")

    async def _monitoring_loop(self):
        """Main 24/7 monitoring loop"""
        logger.info("[YABAI-SI] 24/7 monitoring loop started")

        # v95.13: Helper to check both local and global shutdown
        def _should_continue() -> bool:
            if not self.is_monitoring:
                return False
            try:
                from backend.core.resilience.graceful_shutdown import is_global_shutdown_initiated
                if is_global_shutdown_initiated():
                    return False
            except ImportError:
                pass
            return True

        while _should_continue():
            try:
                # Scan workspace
                await self._scan_workspace()

                # Detect and emit events (Phase 2 event-driven)
                await self._detect_and_emit_events()

                # Track patterns
                await self._track_patterns()

                self.metrics['monitoring_cycles'] += 1

                # Sleep until next cycle
                await asyncio.sleep(self.monitoring_interval)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[YABAI-SI] Error in monitoring loop: {e}", exc_info=True)
                await asyncio.sleep(self.monitoring_interval)

    async def _scan_workspace(self):
        """Scan entire workspace state"""
        try:
            # Query all Spaces
            spaces_data = await self._query_spaces() or []

            # Query all windows
            windows_data = await self._query_windows() or []

            # Build SpaceInfo objects
            new_spaces = {}

            for space in spaces_data:
                space_id = space['id']
                space_windows = [
                    w for w in windows_data if w['space'] == space_id
                ]

                # Convert to WindowInfo
                window_infos = []
                focused_window = None

                for w in space_windows:
                    window_info = WindowInfo(
                        window_id=w['id'],
                        app_name=w['app'],
                        title=w.get('title', ''),
                        frame=w['frame'],
                        is_focused=w.get('has-focus', False),
                        is_fullscreen=w.get('is-native-fullscreen', False),
                        space_id=space_id,
                        stack_index=w.get('stack-index', 0)
                    )
                    window_infos.append(window_info)

                    if window_info.is_focused:
                        focused_window = window_info

                space_info = SpaceInfo(
                    space_id=space_id,
                    space_index=space['index'],
                    space_label=space.get('label'),
                    is_visible=space.get('is-visible', False),
                    is_native_fullscreen=space.get('is-native-fullscreen', False),
                    windows=window_infos,
                    focused_window=focused_window
                )

                new_spaces[space_id] = space_info

            # Update state
            self.previous_focused_space = self.current_focused_space
            self.current_spaces = new_spaces

            # Find currently focused Space
            for space_id, space_info in new_spaces.items():
                if space_info.is_visible:
                    self.current_focused_space = space_id
                    break

            # Detect Space transition
            if (self.previous_focused_space is not None and
                self.current_focused_space is not None and
                self.previous_focused_space != self.current_focused_space):
                await self._handle_space_transition(
                    self.previous_focused_space,
                    self.current_focused_space
                )

            # Update metrics
            self.metrics['spaces_monitored'] = len(new_spaces)
            self.metrics['windows_tracked'] = sum(len(s.windows) for s in new_spaces.values())

        except Exception as e:
            logger.error(f"[YABAI-SI] Error scanning workspace: {e}")

    async def _query_spaces(self) -> List[Dict]:
        """yabai's Spaces, through the one client (backend.core.desktop_truth)."""
        return await self._query("--spaces")

    async def _query_windows(self) -> List[Dict]:
        """yabai's windows, through the one client (backend.core.desktop_truth)."""
        return await self._query("--windows")

    @staticmethod
    async def _query(what: str) -> List[Dict]:
        """One yabai query: its list, or [] when yabai could not list --
        with why. The screens asleep ("no active display") is a fact, not an
        error; the client's budget, classification and self-heal are the
        only ones (the answer is never re-parsed or "repaired" here)."""
        from backend.core.desktop_truth import NO_ACTIVE_DISPLAY, yabai_ask

        reply = await yabai_ask("query", what)
        if reply.ok and isinstance(reply.data, list):
            return reply.data
        if reply.status == NO_ACTIVE_DISPLAY:
            logger.debug("[YABAI-SI] No active display (the screens are asleep): no %s", what)
        else:
            logger.warning("[YABAI-SI] yabai query %s: %s %s", what, reply.status, reply.error)
        return []

    async def _handle_space_transition(self, from_space: int, to_space: int):
        """Handle Space transition"""
        now = time.time()
        dt = datetime.now()

        # Determine trigger app (what was focused before transition)
        trigger_app = None
        if from_space in self.current_spaces:
            from_space_info = self.current_spaces[from_space]
            if from_space_info.focused_window:
                trigger_app = from_space_info.focused_window.app_name

        # Create transition record
        transition = SpaceTransition(
            from_space_id=from_space,
            to_space_id=to_space,
            trigger_app=trigger_app,
            timestamp=now,
            hour_of_day=dt.hour,
            day_of_week=dt.weekday()
        )

        self.space_transition_history.append(transition)
        self.metrics['total_space_changes'] += 1

        logger.info(f"[YABAI-SI] Space transition: {from_space} → {to_space} (trigger: {trigger_app})")

    async def _track_patterns(self):
        """Track usage patterns from current state"""
        now = time.time()
        dt = datetime.now()

        # Track app usage in each Space
        for space_id, space_info in self.current_spaces.items():
            if space_info.focused_window:
                app_name = space_info.focused_window.app_name
                session_key = f"{app_name}_{space_id}"

                if session_key not in self.active_sessions:
                    # Start new session
                    session = AppUsageSession(
                        app_name=app_name,
                        space_id=space_id,
                        start_time=now,
                        end_time=None,
                        duration=None,
                        window_title=space_info.focused_window.title,
                        focus_count=1
                    )
                    self.active_sessions[session_key] = session
                    logger.debug(f"[YABAI-SI] Started session: {app_name} on Space {space_id}")
                else:
                    # Update existing session
                    self.active_sessions[session_key].focus_count += 1

    async def _close_all_sessions(self):
        """Close all active app usage sessions"""
        now = time.time()

        for session_key, session in list(self.active_sessions.items()):
            session.end_time = now
            session.duration = now - session.start_time
            self.session_history.append(session)
            self.metrics['total_sessions_tracked'] += 1

        self.active_sessions.clear()

    def get_metrics(self) -> Dict[str, Any]:
        """Get spatial intelligence metrics"""
        return {
            **self.metrics,
            'yabai_available': self.yabai_available,
            'is_monitoring': self.is_monitoring,
            'active_sessions': len(self.active_sessions),
            'current_focused_space': self.current_focused_space
        }


# ============================================================================
# Singleton Instance
# ============================================================================

_yabai_instance: Optional[YabaiSpatialIntelligence] = None


async def get_yabai_intelligence(
    monitoring_interval: float = 5.0,
    enable_24_7_mode: bool = True
) -> YabaiSpatialIntelligence:
    """
    Get singleton Yabai Spatial Intelligence instance

    Args:
        monitoring_interval: Monitoring interval
        enable_24_7_mode: Enable 24/7 monitoring

    Returns:
        YabaiSpatialIntelligence instance
    """
    global _yabai_instance

    if _yabai_instance is None:
        _yabai_instance = YabaiSpatialIntelligence(
            monitoring_interval=monitoring_interval,
            enable_24_7_mode=enable_24_7_mode
        )
        # Whether yabai answers, asked off the loop before anyone reads it.
        logger.info(f"[YABAI-SI] Yabai available: {await _yabai_instance.refresh_yabai_available()}")

    return _yabai_instance


# ============================================================================
# Example Usage
# ============================================================================

async def main():
    """Example usage"""
    logging.basicConfig(level=logging.INFO)

    print("\n" + "=" * 80)
    print("Yabai Spatial Intelligence - 24/7 Monitoring")
    print("=" * 80)

    # Initialize
    yabai = await get_yabai_intelligence()

    # Start monitoring
    await yabai.start_monitoring()

    # Monitor for 30 seconds
    print("\nMonitoring workspace for 30 seconds...")
    await asyncio.sleep(30)

    # Get metrics
    metrics = yabai.get_metrics()
    print(f"\n📊 Metrics:")
    print(f"   Spaces monitored: {metrics['spaces_monitored']}")
    print(f"   Windows tracked: {metrics['windows_tracked']}")
    print(f"   Space changes: {metrics['total_space_changes']}")
    print(f"   Monitoring cycles: {metrics['monitoring_cycles']}")

    # Stop
    await yabai.stop_monitoring()

    print("\n" + "=" * 80)
    print("✅ Demo complete!")
    print("=" * 80)


if __name__ == "__main__":
    asyncio.run(main())
