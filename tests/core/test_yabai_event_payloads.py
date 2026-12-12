"""Every yabai event carries what its listeners read.

2026-11-17: ``SystemEventMonitor._on_yabai_space_changed`` read
``yabai_event.space_index`` and ``_on_yabai_window_focused`` read
``yabai_event.title`` -- neither was a field of ``YabaiEvent``, so 18 Space
changes and 2 window focuses in one session raised in the listener
("'YabaiEvent' object has no attribute 'space_index'") and reached no one.
"""
from __future__ import annotations

import ast
import asyncio
import dataclasses
import time
from pathlib import Path
from typing import Any, Dict, List, Set

import pytest

from backend.intelligence import yabai_spatial_intelligence as ysi

REPO = Path(__file__).resolve().parents[2]
FIELDS = {f.name for f in dataclasses.fields(ysi.YabaiEvent)}


def _listeners() -> Dict[str, List[ast.FunctionDef]]:
    """Every method registered as a yabai event listener, by file: found from
    the ``register_event_listener(<type>, self.<method>)`` calls themselves."""
    found: Dict[str, List[ast.FunctionDef]] = {}
    for path in (REPO / "backend").rglob("*.py"):
        if "venv" in path.parts:
            continue
        text = path.read_text(errors="ignore")
        if "register_event_listener(" not in text or "YabaiEventType" not in text:
            continue
        tree = ast.parse(text)
        names = {node.args[1].attr for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "register_event_listener"
                 and len(node.args) == 2 and isinstance(node.args[1], ast.Attribute)}
        defs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
        if defs:
            found[str(path.relative_to(REPO))] = defs
    return found


def test_every_field_a_listener_reads_is_a_field_of_the_event():
    listeners = _listeners()
    assert {"backend/macos_helper/system_event_monitor.py", "backend/intelligence/yabai_sai_integration.py",
            "backend/ghost_hands/n_optic_nerve.py"} <= set(listeners)
    missing: Set[str] = set()
    for path, defs in listeners.items():
        for fn in defs:
            event = fn.args.args[1].arg                      # (self, event)
            for node in ast.walk(fn):
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == event:
                    if node.attr not in FIELDS:
                        missing.add(f"{path}:{fn.name} reads {event}.{node.attr}")
    assert not missing, sorted(missing)


def _engine() -> ysi.YabaiSpatialIntelligence:
    """The engine with the state a poll of yabai leaves (two Spaces; a window
    that focuses, one that appears, one that moves and resizes, one that goes)."""
    engine = ysi.YabaiSpatialIntelligence.__new__(ysi.YabaiSpatialIntelligence)
    win = lambda wid, app, title, space, focused=False, frame=None: ysi.WindowInfo(  # noqa: E731
        window_id=wid, app_name=app, title=title, frame=frame or {"x": 0, "y": 0, "w": 10, "h": 10},
        is_focused=focused, is_fullscreen=False, space_id=space, stack_index=0)
    notes = win(1, "Notes", "Shopping", 37902, focused=True)
    new = win(2, "TextEdit", "Untitled", 37902)
    moved = win(3, "Safari", "News", 37902, frame={"x": 5, "y": 5, "w": 20, "h": 20})
    engine.current_spaces = {
        36730: ysi.SpaceInfo(space_id=36730, space_index=1, space_label=None, is_visible=False,
                             is_native_fullscreen=False, windows=[], focused_window=None),
        37902: ysi.SpaceInfo(space_id=37902, space_index=2, space_label=None, is_visible=True,
                             is_native_fullscreen=False, windows=[notes, new, moved], focused_window=notes),
    }
    engine.current_focused_space, engine.previous_focused_space = 37902, 36730
    engine.previous_app_list = {"Notes", "Safari", "Mail"}
    engine.previous_window_state = {
        1: {"app": "Notes", "space": 37902, "frame": notes.frame, "fullscreen": False, "title": "Shopping"},
        3: {"app": "Safari", "space": 36730, "frame": {"x": 0, "y": 0, "w": 10, "h": 10}, "fullscreen": False,
            "title": "News"},
        4: {"app": "Mail", "space": 36730, "frame": {"x": 0, "y": 0, "w": 10, "h": 10}, "fullscreen": False,
            "title": "Inbox"},
    }
    engine.emitted = []

    async def emit(event):
        engine.emitted.append(event)
    engine._emit_event = emit
    return engine


def test_every_event_a_poll_emits_carries_its_space_index_and_title():
    engine = _engine()
    asyncio.run(engine._detect_and_emit_events())
    by_type = {e.event_type: e for e in engine.emitted}
    assert set(by_type) >= {ysi.YabaiEventType.SPACE_CHANGED, ysi.YabaiEventType.WINDOW_FOCUSED,
                            ysi.YabaiEventType.WINDOW_CREATED, ysi.YabaiEventType.WINDOW_DESTROYED,
                            ysi.YabaiEventType.WINDOW_MOVED, ysi.YabaiEventType.WINDOW_RESIZED,
                            ysi.YabaiEventType.APP_LAUNCHED, ysi.YabaiEventType.APP_TERMINATED}
    assert by_type[ysi.YabaiEventType.SPACE_CHANGED].space_index == 2
    focused = by_type[ysi.YabaiEventType.WINDOW_FOCUSED]
    assert (focused.title, focused.space_index) == ("Shopping", 2)
    assert by_type[ysi.YabaiEventType.WINDOW_CREATED].title == "Untitled"
    assert by_type[ysi.YabaiEventType.WINDOW_DESTROYED].title == "Inbox"
    moved = by_type[ysi.YabaiEventType.WINDOW_MOVED]
    assert (moved.title, moved.space_index, moved.metadata["from_space"]) == ("News", 2, 36730)
    assert by_type[ysi.YabaiEventType.WINDOW_RESIZED].title == "News"


def test_the_system_event_monitor_turns_every_event_it_listens_to_into_its_own():
    """The listeners themselves, given what a poll emits: none raises, and the
    Space's position and the window's title arrive."""
    from backend.macos_helper import system_event_monitor as sem

    engine = _engine()
    asyncio.run(engine._detect_and_emit_events())
    monitor = sem.SystemEventMonitor.__new__(sem.SystemEventMonitor)
    monitor._current_space = 36730
    out: List[Any] = []

    async def emit(event):
        out.append(event)
    monitor._emit_event = emit
    handlers = {ysi.YabaiEventType.SPACE_CHANGED: monitor._on_yabai_space_changed,
                ysi.YabaiEventType.WINDOW_FOCUSED: monitor._on_yabai_window_focused,
                ysi.YabaiEventType.APP_LAUNCHED: monitor._on_yabai_app_launched}

    async def deliver():
        for event in engine.emitted:
            handler = handlers.get(event.event_type)
            if handler is not None:
                await handler(event)
    asyncio.run(deliver())
    space = next(e for e in out if getattr(e, "space_id", None) == 37902 and hasattr(e, "space_index"))
    assert space.space_index == 2 and space.previous_space_id == 36730
    assert any(getattr(e, "window_title", None) == "Shopping" or (getattr(e, "data", {}) or {}).get("window_title")
               == "Shopping" for e in out)
    assert monitor._current_space == 37902


def test_an_event_without_a_space_or_window_has_none_not_a_guess():
    event = ysi.YabaiEvent(ysi.YabaiEventType.APP_LAUNCHED, time.time(), None, None, "Notes", {})
    assert event.space_index is None and event.title is None
